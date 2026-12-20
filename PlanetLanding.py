from __future__ import annotations

import math
import time
from time import sleep

from EDAP_data import FlagsDocked, FlagsHasLatLong, FlagsLanded, FlagsSupercruise, Flags2GlideMode
from EDlogger import logger

"""
File: PlanetLanding.py

Description:
  PROTOTYPE. Flies from supercruise to a planetary port and docks there. Used by Construction Assist, only if
  'Construction_PlanetPorts' is on.

  The attitude of the ship is not known, but the status file has the position and altitude near a planet. While we fly
  towards the port, two positions give a line, and the port is where this line meets the surface. The planet is curved,
  so the descent gets flatter on the way. What counts is the angle at the start of the glide, which is only possible
  from about 5 to 60 degrees.
"""

# Angle in degrees at the start of the glide. Above 60 the glide fails and the ship is damaged. If it is too flat, the
# glide ends far from the port and close to the ground.
MIN_ANGLE, MAX_ANGLE = 22, 48
DETOUR_MIN_ANGLE, DETOUR_MAX_ANGLE = 30, 42  # A detour ends within these
GLIDE_ALTITUDE = 25000  # m, about where the glide starts
# Below this altitude in m the glide is near. There is no room to turn away, so only avoid an angle that would fail.
COMMIT_ALTITUDE = 60000
COMMIT_MIN_ANGLE, COMMIT_MAX_ANGLE = 10, 55
DOCKING_RANGE = 7.2  # km
MIN_ALTITUDE = 1500  # Lowest altitude in m before docking is requested
APPROACH_SECS = 15 * 60
MAX_DETOURS = 12


class PlanetLandingError(Exception):
    """ The landing was given up. The message is the reason shown to the user. """


def ground_distance(a: dict, b: dict) -> float:
    """ Distance over the ground in m between two positions from the status file. """
    lat1, lat2 = math.radians(a['Latitude']), math.radians(b['Latitude'])
    dlat, dlon = lat2 - lat1, math.radians(b['Longitude'] - a['Longitude'])
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * (a['PlanetRadius'] + (a['Altitude'] + b['Altitude']) / 2) * math.asin(min(1.0, math.sqrt(h)))


def descent_angle(a: dict, b: dict) -> float | None:
    """ Angle of descent in degrees on the way from a to b, negative if we climbed. None if we hardly moved. """
    down, ground = a['Altitude'] - b['Altitude'], ground_distance(a, b)
    if math.hypot(down, ground) < 50:
        return None
    return math.degrees(math.atan2(down, ground))


def to_xyz(pos: dict) -> tuple[float, float, float]:
    """ Position in m from the centre of the planet. """
    lat, lon = math.radians(pos['Latitude']), math.radians(pos['Longitude'])
    r = pos['PlanetRadius'] + pos['Altitude']
    return r * math.cos(lat) * math.cos(lon), r * math.cos(lat) * math.sin(lon), r * math.sin(lat)


def find_port(a: dict, b: dict) -> tuple[float, float, float] | None:
    """ Where the line from a to b meets the surface. None if it misses the planet. """
    p, q = to_xyz(a), to_xyz(b)
    length = math.dist(p, q)
    if length < 50:
        return None
    d = [(y - x) / length for x, y in zip(p, q)]
    along = sum(x * y for x, y in zip(q, d))
    root = along ** 2 - sum(x * x for x in q) + b['PlanetRadius'] ** 2
    if root < 0 or along > 0:
        return None
    way = -along - math.sqrt(root)
    return tuple(x + way * y for x, y in zip(q, d))


def glide_angle(pos: dict, port: tuple[float, float, float]) -> float:
    """ Angle of descent at the start of the glide, if we fly straight from here to the port. Negative if the port is
    below the horizon. """
    xyz, radius = to_xyz(pos), pos['PlanetRadius']
    way = max(1.0, math.dist(xyz, port))
    # Height of the ship above the horizon, as seen from the port
    up = (sum(x * x for x in xyz) - radius ** 2 - way ** 2) / (2 * radius * way)
    if up <= 0:
        return math.degrees(math.asin(max(-1.0, up)))
    cos = math.sqrt(1 - min(1.0, up) ** 2) * radius / (radius + min(GLIDE_ALTITUDE, pos['Altitude']))
    return math.degrees(math.acos(min(1.0, cos)))


class PlanetLanding:
    def __init__(self, ap):
        self.ap = ap

    def land(self, station: str):
        """ Fly to the targeted port and dock. Raises PlanetLandingError if that fails, with the ship stopped. """
        try:
            self._approach(station)
            self._glide()
            self._fly_to_port()
            self.ap.request_docking_and_wait()
        except Exception as e:
            self._stop()
            if isinstance(e, PlanetLandingError):
                raise
            logger.exception("Planet landing failed")
            raise PlanetLandingError(f"The landing at {station} failed: {e}") from e

    # --- Data ---

    def _flag(self, flag: int) -> bool:
        return self.ap.status.get_flag(flag)

    def _gliding(self) -> bool:
        return self.ap.status.get_flag2(Flags2GlideMode)

    def _position(self) -> dict | None:
        """ Position from the status file, or None if we are not near a planet. """
        data = self.ap.status.get_cleaned_data() or {}
        if any(data.get(key) is None for key in ('Latitude', 'Longitude', 'Altitude', 'PlanetRadius')):
            return None
        return dict(data)

    def _fly_straight(self, secs: float = 8) -> tuple[dict, dict] | None:
        """ Fly straight on. Returns the positions before and after, or None if there are none. """
        start = self._position()
        end = time.time() + secs
        while start and time.time() < end and self._flag(FlagsSupercruise):
            sleep(0.5)
            now = self._position()
            if now and (now['timestamp'] - start['timestamp']).total_seconds() >= 2:
                return start, now
        return None

    def _measure_descent(self) -> float | None:
        """ Angle of descent in degrees at the moment. None if it cannot be measured. """
        way = self._fly_straight()
        return descent_angle(*way) if way else None

    # --- Flight ---

    def _approach(self, station: str):
        """ Fly in supercruise until the glide starts. """
        ap = self.ap
        if self._flag(FlagsDocked) or self._flag(FlagsLanded):
            ap.waypoint_undock_seq()
        ap.sc_engage(False)
        ap.ap_ckb('log+vce', f"Approaching {station} on a planet")
        ap.update_ap_status("Planet approach")
        ap.set_throttle_50()

        detours = 0
        port = None  # Where the port is, once measured
        end = time.time() + APPROACH_SECS
        while time.time() < end:
            if not self._flag(FlagsSupercruise):
                # The flag for the glide may come a moment later
                if any(self._gliding() or sleep(0.5) for _ in range(8)):
                    return
                raise PlanetLandingError("The ship left supercruise without a glide.")
            if ap.interdiction_check():
                ap.set_throttle_50()

            position = self._position()
            if port and position and position['Altitude'] < COMMIT_ALTITUDE:
                angle = glide_angle(position, port)
                if COMMIT_MIN_ANGLE <= angle <= COMMIT_MAX_ANGLE:
                    self._steer(max_turn=10)
                    sleep(0.5)
                    continue

            off = ap.look_for_target()
            if off is None or off['tar_behind'] or max(abs(off['pit']), abs(off['yaw'])) > 4:
                if not self._flag(FlagsSupercruise):
                    continue
                ap.compass_align(ap.scrReg)
                off = ap.look_for_target()
                if off is None or off['tar_behind']:
                    continue

            reason = port = None
            climb = False
            if off['tar_occ']:
                reason = "The port is on the far side of the planet"
            elif self._flag(FlagsHasLatLong):
                way = self._fly_straight()
                port = find_port(*way) if way else None
                if port:
                    angle = glide_angle(way[1], port)
                    logger.debug(f"Angle at the start of the glide: {angle:.0f}, altitude: {way[1]['Altitude']} m")
                    if angle > MAX_ANGLE:
                        reason = f"The descent is too steep ({angle:.0f} degrees)"
                    elif angle < MIN_ANGLE:
                        reason = f"The descent is too flat ({angle:.0f} degrees)"
                        climb = True
            else:
                sleep(1)

            if reason and self._flag(FlagsSupercruise):
                detours += 1
                if detours > MAX_DETOURS:
                    raise PlanetLandingError("No way to the port was found.")
                ap.ap_ckb('log', f"{reason}, flying around.")
                self._detour(port, climb)
        raise PlanetLandingError("The approach took too long.")

    def _detour(self, port, climb: bool):
        """ Leave the line to the port until the descent from there is neither too steep nor too flat.
        @param port: Where the port is, or None if that is not known.
        @param climb: Fly up, otherwise sideways.
        """
        ap = self.ap
        ap.ship_control.pitch_up_down(100)  # The port is ahead, so this is past the planet
        start = self._position()
        if start is None:
            # Far from the planet
            ap.set_throttle_100()
            sleep(20)
        else:
            self._stop_descending(-35 if climb else 3)
            end = time.time() + 150
            check = time.time() + 10
            while time.time() < end and self._flag(FlagsSupercruise):
                sleep(1)
                now = self._position()
                if now is None:
                    # Too high for the position, so move on from here to get a different angle
                    ap.set_throttle_100()
                    sleep(7)
                    break
                if port:
                    angle = glide_angle(now, port)
                    if angle >= DETOUR_MIN_ANGLE if climb else angle <= DETOUR_MAX_ANGLE:
                        break
                elif ground_distance(start, now) > 1.2 * now['Altitude']:
                    break
                if time.time() > check:
                    if now['Altitude'] < 4 * GLIDE_ALTITUDE:
                        self._stop_descending(-10)
                    check = time.time() + 10
        ap.set_throttle_50()
        ap.compass_align(ap.scrReg)

    def _stop_descending(self, limit: float):
        """ Turn until the angle of descent is below the limit. We do not know which way is up, so try it out. """
        ctrl = self.ap.ship_control
        angle = self._measure_descent()
        turn, worse = 35, 0
        for _ in range(8):
            if angle is None or angle <= limit:
                return
            ctrl.pitch_up_down(turn)
            new = self._measure_descent()
            if new is None:
                return
            if new > angle - 5:
                # Wrong way, or sideways. After trying both ways, roll to pitch in another plane.
                turn, worse = -turn, worse + 1
                if worse == 2:
                    ctrl.roll_clockwise_anticlockwise(90)
                    worse = 0
            angle = new
        logger.debug(f"Still descending at {angle} degrees")

    def _glide(self):
        """ Wait for the end of the glide, and keep the nose on the port. """
        ap = self.ap
        ap.ap_ckb('log+vce', "Gliding")
        end = time.time() + 120
        while self._gliding():
            if time.time() > end:
                raise PlanetLandingError("The glide did not end.")
            self._steer(max_turn=10)
            sleep(0.5)

    def _steer(self, max_turn: float):
        """ One small correction towards the target. """
        off = self.ap.get_compass_target_offset()
        if off is None or off['tar_behind']:
            return
        for key, turn in (('pit', self.ap.ship_control.pitch_up_down), ('yaw', self.ap.ship_control.yaw_right_left)):
            if abs(off[key]) > 3:
                turn(max(-max_turn, min(max_turn, off[key])))

    def _fly_to_port(self):
        """ After the glide, fly on until we can request docking. """
        ap = self.ap
        ap.ap_ckb('log', "Flying to the port")
        ap.set_throttle_50()
        close = 0
        seen = time.time()  # When we last read the distance
        end = time.time() + 300
        while time.time() < end:
            distance = ap.get_target_distance()
            position = self._position()
            logger.debug(f"Distance to the port: {distance} km, altitude: {position and position['Altitude']} m")
            if distance is not None:
                seen = time.time()
                close = close + 1 if distance <= DOCKING_RANGE else 0
                if close >= 2:  # In case of a misread
                    ap.set_throttle_0()
                    sleep(3)
                    return
            elif time.time() - seen > 30:
                raise PlanetLandingError("The distance to the port could not be read.")

            if position and position['Altitude'] < MIN_ALTITUDE:
                # We do not know which way is up. The ship hovers at zero throttle.
                raise PlanetLandingError("Too low and still too far from the port.")
            if not close:
                self._steer(max_turn=20)
            sleep(0.3)
        raise PlanetLandingError("The port was not reached after the glide.")

    def _stop(self):
        """ Leave the ship in a safe state for the user. """
        try:
            if self._flag(FlagsDocked):
                return
            if self._flag(FlagsSupercruise):
                self.ap.ship_control.pitch_up_down(110)  # Away from the planet
            self.ap.set_throttle_0()  # The ship hovers in normal space
        except Exception:
            logger.exception("Could not stop the ship")
