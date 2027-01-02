"""
GPS Guard in TaxiFlow: is a driver's GPS spoofed?

The detector lives in its own project, github.com/abdulkareem123alatrash-cpu/gps-guard,
installed as the Python package `gpsguard`. TaxiFlow keeps every position report
(phone position, speed, accuracy and the taximeter's distance), and in each round of
the background job it gives GPS Guard the last ten minutes of every car that has
sent something new.

When GPS Guard says the GPS looks spoofed, TaxiFlow saves a GPS flag with the reason
(at most one every 30 s per car). The monitor turns recent flags into an alarm in
traffic control, and a ride with a flag is marked for a traffic controller to check.

  * The rules always run; they need no training.
  * Set GPS_GUARD_MODEL to GPS Guard's trained model (models/detectors.pkl) to add
    the Random Forest.
  * Without a taximeter reading there is nothing to compare against, so no checks run.
  * If the package isn't installed, TaxiFlow runs as before and says so once in the log.
"""

import logging
from datetime import datetime, timedelta

import pandas as pd
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, joinedload

from . import rides
from .config import get_settings
from .models import GpsFlag, PositionReport, Shift
from .realtime import hub

try:
    from gpsguard.live import LiveDetector
except ImportError:                      # the package is optional
    LiveDetector = None

log = logging.getLogger("taxiflow.gps_guard")

HISTORY_S = 600          # the detector looks at the last ten minutes
FLAG_EVERY_S = 30        # at most one saved flag per car this often
ALARM_FOR_S = 120        # an alarm stays this long after the last flag
KEEP_REPORTS_H = 24      # reports older than this are deleted


class Guard:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._detector = None
        self._loaded = False
        self._checked: dict[int, datetime] = {}
        self._last_cleanup: datetime | None = None

    def detector(self):
        if not self._loaded:
            self._loaded = True
            settings = get_settings()
            if not settings.gps_guard:
                log.info("GPS Guard is switched off (GPS_GUARD=false)")
            elif LiveDetector is None:
                log.warning("GPS Guard is not installed: pip install -r requirements.txt")
            else:
                try:
                    self._detector = LiveDetector(settings.gps_guard_model or None)
                except Exception:  # noqa: BLE001 – a broken model file must not stop TaxiFlow
                    log.exception("Could not load the GPS Guard model – running the rules only")
                    self._detector = LiveDetector(None)
                log.info("GPS Guard is on (%s)", "rules + model" if self._detector.has_model else "rules")
        return self._detector

    def status(self) -> dict:
        d = self.detector()
        return {"on": d is not None, "installed": LiveDetector is not None,
                "model": bool(d is not None and d.has_model)}

    def reports(self, db: Session, shift: Shift, at: datetime) -> pd.DataFrame:
        rows = db.execute(select(PositionReport.at, PositionReport.lat, PositionReport.lon, PositionReport.speed_kmh,
                                 PositionReport.accuracy_m, PositionReport.odometer_m)
                          .where(PositionReport.shift_id == shift.id,
                                 PositionReport.at >= at - timedelta(seconds=HISTORY_S))
                          .order_by(PositionReport.at)).all()
        df = pd.DataFrame(rows, columns=["at", "lat", "lon", "speed_kmh", "accuracy_m", "odometer_m"])
        if df.empty:
            return df
        df["t"] = [(rides.aware(a) - at).total_seconds() for a in df["at"]]
        df["speed_kmh"] = df.speed_kmh.fillna(0.0)
        df["accuracy_m"] = df.accuracy_m.fillna(10.0)
        return df

    def check_shift(self, db: Session, shift: Shift, at: datetime | None = None):
        """Run GPS Guard on one car's recent reports; save a flag if it raises an alarm."""
        detector = self.detector()
        if detector is None:
            return None
        at = at or rides.now()
        verdict = detector.check(self.reports(db, shift, at))
        if verdict is None or not verdict.alarm:
            return verdict
        last = db.scalar(select(GpsFlag.at).where(GpsFlag.shift_id == shift.id).order_by(GpsFlag.at.desc()).limit(1))
        if last is None or (at - rides.aware(last)).total_seconds() >= FLAG_EVERY_S:
            ride = rides.current_ride(db, shift)
            flag = GpsFlag(shift_id=shift.id, ride_id=ride.id if ride else None, at=at, reason=verdict.reason[:300],
                           source=verdict.source, score=verdict.score, rules=",".join(verdict.rules))
            db.add(flag)
            db.commit()
            hub.publish_from_thread("staff", {"type": "gps.flag", "shift_id": shift.id, "reason": flag.reason,
                                              "source": flag.source})
        return verdict

    def run(self, db: Session, at: datetime | None = None) -> int:
        """Check every car that has sent a report since its last check. Returns how many."""
        if self.detector() is None:
            return 0
        at = at or rides.now()
        shifts = db.scalars(select(Shift).options(joinedload(Shift.vehicle), joinedload(Shift.driver))
                            .where(Shift.ended_at.is_(None), Shift.position_at.is_not(None))).unique().all()
        checked = 0
        for shift in shifts:
            seen = rides.aware(shift.position_at)
            if self._checked.get(shift.id) is not None and seen <= self._checked[shift.id]:
                continue
            self._checked[shift.id] = seen
            try:
                self.check_shift(db, shift, at)
                checked += 1
            except Exception:  # noqa: BLE001 – one car's odd data must not stop the others
                db.rollback()
                log.exception("GPS Guard failed for shift %s", shift.id)
        if self._last_cleanup is None or (at - self._last_cleanup).total_seconds() > 3600:
            self._last_cleanup = at
            db.execute(delete(PositionReport).where(PositionReport.at < at - timedelta(hours=KEEP_REPORTS_H)))
            db.commit()
        return checked

    def recent_flags(self, db: Session, at: datetime | None = None) -> dict[int, GpsFlag]:
        """The newest flag per car from the last ALARM_FOR_S seconds."""
        at = at or rides.now()
        flags = db.scalars(select(GpsFlag).where(GpsFlag.at >= at - timedelta(seconds=ALARM_FOR_S))
                           .order_by(GpsFlag.at)).all()
        return {f.shift_id: f for f in flags}


guard = Guard()
