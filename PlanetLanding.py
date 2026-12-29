from __future__ import annotations

import math
import re
import time
from time import sleep

from EDAP_data import (FlagsDocked, FlagsHasLatLong, FlagsLanded, FlagsSupercruise, Flags2GlideMode,
                       Flags2SupercruiseAssistActive)
from EDlogger import logger
from Screen_Regions import get_centred_image

"""
File: PlanetLanding.py

Description:
  PROTOTYPE. Flies from supercruise to a planetary port and docks there. Used by Construction Assist, only if
  'Construction_PlanetPorts' is on.

  What counts is the angle at the start of the glide, which is only possible from about 5 to 60 degrees. Flying
  straight at the port, this is the height of the ship above the horizon as seen from the port, see glide_angle(). It
  stays the same all the way down, so the moment to dive decides it.

  With a Supercruise Assist module (_orbit_approach): the module does not land, but it flies into an orbit at a steady
  height that passes over the port. There the nose points along the ground track, so the compass angle to the target is
  how far the port is below level, which gives where the port is. The orbit is regular, so we know when the angle will
  be right, and dive a little earlier, as turning takes time. We turn the module off in the panel first: steering only
  pauses it. If we miss it, the module flies the next round.

  Without the module (_approach): the attitude of the ship is not known, but the status file has the position and
  altitude near a planet. While we fly towards the port, two positions give a line, and the port is where this line
  meets the surface.
"""

# Angle in degrees at the start of the glide. Above 60 the glide fails and the ship is damaged. If it is too flat, the
# glide ends far from the port and close to the ground.
MIN_ANGLE, MAX_ANGLE = 22, 48
DETOUR_MIN_ANGLE, DETOUR_MAX_ANGLE = 30, 42  # A detour ends within these
GLIDE_ALTITUDE = 25000  # m, about where the glide starts
GLIDE_END_ALTITUDE = 10000  # m, below this out of supercruise the glide is over
# Below this altitude in m the glide is near. There is no room to turn away, so only avoid an angle that would fail.
COMMIT_ALTITUDE = 60000
COMMIT_MIN_ANGLE, COMMIT_MAX_ANGLE = 10, 58
HALF_MIN_ANGLE, HALF_MAX_ANGLE = 20, 56  # At half the height, the dive from the orbit goes on within these
DIVE_UNTIL_ANGLE = 25  # Do not start a dive from the orbit later than this angle
LINE_UP_SECS = 40  # First guess of how long turning the module off and pointing at the port take (game: 32-41 s)
AIM_GAIN, MAX_AIM = 1.0, 30  # In the dive, aim this much steeper than the port per degree too steep, at most MAX_AIM
UNITS = {'LS': 299792458.0, 'MM': 1e6, 'KM': 1e3, 'M': 1.0}  # Distances in the target panel, in m
DOCKING_RANGE = 7.2  # km
MIN_ALTITUDE = 1500  # Lowest altitude in m before docking is requested
APPROACH_SECS = 15 * 60
MAX_DETOURS = 12
# Orbit approach. In the game (Gendens A 3) the orbit was at half the planet's radius, at 77 km/s, and a straight dive
# at 30 degrees above the port's horizon kept that angle to the glide.
DIVE_ANGLE = 34  # Glide angle to aim for when leaving the orbit
LATE = 8  # Degrees past the moment to dive at which we wait for the next round instead
MAX_DIVES = 4
PORT_FIXES = 3  # Port positions from the compass that must agree
PORT_FIX_SECS = 4  # over at least this time
PORT_SPREAD = 0.03  # How far apart they may be, as part of the planet's radius
STEADY_ALTITUDE = 0.01  # The orbit is steady if the altitude changes by less than this part per second
ORBIT_APPROACH = True  # Use it if the ship has a Supercruise Assist module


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
    return distance_angle(pos, math.dist(to_xyz(pos), port))


def distance_angle(pos: dict, way: float) -> float:
    """ glide_angle() from the distance to the port in m, as the target panel shows it. """
    xyz, radius = to_xyz(pos), pos['PlanetRadius']
    way = max(1.0, way)
    # Height of the ship above the horizon, as seen from the port
    up = (sum(x * x for x in xyz) - radius ** 2 - way ** 2) / (2 * radius * way)
    if up <= 0:
        return math.degrees(math.asin(max(-1.0, up)))
    cos = math.sqrt(1 - min(1.0, up) ** 2) * radius / (radius + min(GLIDE_ALTITUDE, pos['Altitude']))
    return math.degrees(math.acos(min(1.0, cos)))


def _dot(a, b) -> float:
    return sum(x * y for x, y in zip(a, b))


def _cross(a, b) -> tuple[float, float, float]:
    return a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]


def _rotate(v, axis, rad: float) -> tuple[float, float, float]:
    """ v rotated about a unit axis (Rodrigues). """
    c, s, k = math.cos(rad), math.sin(rad), _cross(axis, v)
    return tuple(x * c + y * s + a * _dot(axis, v) * (1 - c) for x, y, a in zip(v, k, axis))


def from_xyz(xyz, radius: float) -> dict:
    """ Position as in the status file, from m from the centre of the planet. """
    r = math.sqrt(_dot(xyz, xyz))
    return {'Latitude': math.degrees(math.asin(xyz[2] / r)), 'Longitude': math.degrees(math.atan2(xyz[1], xyz[0])),
            'Altitude': r - radius, 'PlanetRadius': radius}


def offset_angle(off) -> float | None:
    """ Angle in degrees between the nose and the target, from the compass. None if the target is behind or unknown.
    The compass shows the target's direction as x and y on a disc, and get_nav_offset() made pitch and yaw from that:
    pitch = asin(y / sqrt(1 - x^2)), yaw = asin(x / sqrt(1 - y^2)). This goes back to x and y. """
    if off is None or off.get('tar_behind'):
        return None
    s, c = math.sin(math.radians(off['pit'])), math.sin(math.radians(off['yaw']))
    d = 1 - (s * c) ** 2
    if d <= 1e-9:
        return 90.0
    x2, y2 = c * c * (1 - s * s) / d, s * s * (1 - c * c) / d
    return math.degrees(math.asin(min(1.0, math.sqrt(x2 + y2))))


def surface_point(pos: dict, heading: float, depression: float) -> tuple[float, float, float] | None:
    """ Where a line from the ship meets the surface, in the direction of the heading and this far below level, in
    degrees. None if it misses the planet. """
    lat, lon, h, a = (math.radians(x) for x in (pos['Latitude'], pos['Longitude'], heading, depression))
    up = (math.cos(lat) * math.cos(lon), math.cos(lat) * math.sin(lon), math.sin(lat))
    north = (-math.sin(lat) * math.cos(lon), -math.sin(lat) * math.sin(lon), math.cos(lat))
    east = (-math.sin(lon), math.cos(lon), 0.0)
    d = tuple((n * math.cos(h) + e * math.sin(h)) * math.cos(a) - u * math.sin(a) for n, e, u in zip(north, east, up))
    q = to_xyz(pos)
    along = _dot(q, d)
    root = along ** 2 - _dot(q, q) + pos['PlanetRadius'] ** 2
    if root < 0 or along > 0:
        return None
    way = -along - math.sqrt(root)
    return tuple(x + way * y for x, y in zip(q, d))


def advance(earlier: dict, now: dict, secs: float) -> dict | None:
    """ Where we will be after secs more, on the same great circle at the same speed, as in an orbit. None if the two
    positions are at the same time or place. """
    dt = (now['timestamp'] - earlier['timestamp']).total_seconds()
    p, q = to_xyz(earlier), to_xyz(now)
    axis = _cross(p, q)
    size = math.sqrt(_dot(axis, axis))
    if dt <= 0 or size < 1:
        return None
    axis = tuple(x / size for x in axis)
    angle = math.acos(max(-1.0, min(1.0, _dot(p, q) / math.sqrt(_dot(p, p) * _dot(q, q)))))
    pos = from_xyz(_rotate(q, axis, angle / dt * secs), now['PlanetRadius'])
    pos['Altitude'] = now['Altitude']
    return pos


class PlanetLanding:
    def __init__(self, ap):
        self.ap = ap

    def land(self, station: str):
        """ Fly to the targeted port and dock. Raises PlanetLandingError if that fails, with the ship stopped. """
        try:
            if self.ap.jn.ship_state().get('has_supercruise_assist') and ORBIT_APPROACH:
                self._orbit_approach(station)
            else:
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

    def _glide_started(self) -> bool:
        """ Out of supercruise: did the glide start? Its flag may come a moment later. A short glide may also be over
        already, for example while we were turning, and then we are low over the planet. """
        if any(self._gliding() or sleep(0.5) for _ in range(8)):
            return True
        # A glide ends at about 4 km (seen at three ports), a failed one drops us where it would start, at about 25 km
        pos = self._position()
        if pos and pos['Altitude'] < GLIDE_END_ALTITUDE:
            logger.debug(f"The glide is over already, altitude {pos['Altitude']} m")
            return True
        return False

    def _sca_active(self) -> bool:
        return self.ap.status.get_flag2(Flags2SupercruiseAssistActive)

    @staticmethod
    def _agreed_port(fixes: list, radius: float) -> tuple[float, float, float] | None:
        """ The port, if the last positions found for it agree over some time. A port on the far side of the planet
        shows steeply below too, through the planet, and then the line meets the near side right below us. That point
        moves with the ship, so it does not agree over time.
        @param fixes: (time in s, position) """
        if len(fixes) < PORT_FIXES:
            return None
        last = [f for f in fixes if fixes[-1][0] - f[0] <= 2 * PORT_FIX_SECS]
        if len(last) < PORT_FIXES or last[-1][0] - last[0][0] < PORT_FIX_SECS:
            return None
        mean = tuple(sum(f[1][i] for f in last) / len(last) for i in range(3))
        if max(math.dist(f[1], mean) for f in last) > PORT_SPREAD * radius:
            return None
        return mean

    # --- Flight ---

    def _sca_on(self, station: str) -> bool:
        """ Let the ship's Supercruise Assist module fly to the port. It only starts once we are aligned. """
        ap = self.ap
        if self._sca_active():
            return True
        ap.compass_align(ap.scrReg)
        if not ap.nav_panel.engage_supercruise_assist(station):
            return False
        ap.set_throttle_50()  # It needs the throttle in the blue zone
        return any(self._sca_active() or sleep(0.5) for _ in range(20))

    def _sca_off(self, station: str) -> bool:
        """ Turn the module off in the navigation panel. Steering only pauses it: its flag goes off, and it flies back
        to its orbit as soon as we stop steering (seen in the game). So always ask the panel, which only presses the
        button if it reads 'DEACTIVATE', and check that the flag stays off. """
        self.ap.nav_panel.disengage_supercruise_assist(station)
        off_since = None
        for _ in range(20):
            if self._sca_active():
                off_since = None
            elif off_since is None:
                off_since = time.time()
            elif time.time() - off_since >= 2:
                return True
            sleep(0.5)
        return False

    def _orbit_approach(self, station: str):
        """ Fly in supercruise until the glide starts: the ship's Supercruise Assist module flies into an orbit over the
        port, and we dive from there when the angle is right. """
        ap = self.ap
        if self._flag(FlagsDocked) or self._flag(FlagsLanded):
            ap.waypoint_undock_seq()
        ap.sc_engage(False)
        ap.ap_ckb('log+vce', f"Approaching {station} on a planet, from orbit")
        ap.update_ap_status("Planet approach")

        dives, failed_starts = 0, 0
        self._line_up_secs = LINE_UP_SECS
        angles = []  # (time, glide angle) in the orbit
        orbit = []  # Positions in the steady orbit, oldest first
        end = time.time() + APPROACH_SECS
        while time.time() < end:
            if not self._flag(FlagsSupercruise):
                if self._glide_started():
                    return
                raise PlanetLandingError("The ship left supercruise without a glide.")
            if ap.interdiction_check():
                orbit.clear()
            if not self._sca_active():
                orbit.clear()
                if not self._sca_on(station):
                    failed_starts += 1
                    if failed_starts >= 3:
                        raise PlanetLandingError("The ship's Supercruise Assist did not start.")
                continue

            pos = self._position()
            if pos is None or pos.get('Heading') is None:
                sleep(1)  # Still far from the planet
                continue
            if orbit and pos['timestamp'] <= orbit[-1]['timestamp']:
                sleep(0.2)
                continue
            if orbit:
                secs = (pos['timestamp'] - orbit[-1]['timestamp']).total_seconds()
                if abs(pos['Altitude'] - orbit[-1]['Altitude']) > STEADY_ALTITUDE * pos['Altitude'] * secs:
                    orbit.clear()  # Not in the orbit yet
            orbit = (orbit + [pos])[-10:]
            if len(orbit) < 2:
                continue

            # The angle from the distance to the port. The compass alone cannot tell a port behind the horizon from a
            # point in front of it on the ground (seen in the game).
            now = self._port_angle(pos)
            if now is None:
                continue
            angles = [(t, a) for t, a in angles if time.time() - t < 8] + [(time.time(), now)]
            first = next(((t, a) for t, a in angles if time.time() - t >= 3), None)
            if first is None:
                continue
            rate = (now - first[1]) / (time.time() - first[0])
            then = now + rate * self._line_up_secs  # When we point at the port
            logger.debug(f"Orbit: glide angle now {now:.1f}, after lining up {then:.1f}, "
                         f"altitude {pos['Altitude']:.0f} m")
            # Roughly: the dive steers the rest (see _dive()). Never late in a round: no turn can make a steep start good.
            if rate <= 0 or then < DIVE_ANGLE or now > DIVE_UNTIL_ANGLE:
                self._show_countdown(rate, then)
                continue

            dives += 1
            if dives > MAX_DIVES:
                raise PlanetLandingError("No good moment to dive from the orbit was found.")
            missed = self._dive(station)
            angles.clear()
            if missed is None:
                continue  # Out of supercruise, see above
            ap.ap_ckb('log', f"The dive would be at {missed:.0f} degrees, back to the orbit.")
            orbit.clear()
        raise PlanetLandingError("The approach took too long.")

    def _show_countdown(self, rate: float, then: float):
        """ About when the dive starts, in the status line of the window. The angle does not rise evenly, so this is
        rough. """
        if rate > 0 and then < DIVE_ANGLE:
            text = f"Planet approach: dive in about {5 * round((DIVE_ANGLE - then) / rate / 5)} s"
        else:
            text = "Planet approach: waiting for the port to come round"
        if text != getattr(self, '_status_text', None):
            self._status_text = text
            self.ap.update_ap_status(text)

    def _dive(self, station: str) -> float | None:
        """ Leave the orbit and dive to the port. A straight dive keeps the glide angle. Pointing a little short of the
        port (steeper) makes it fall, a little beyond it (flatter) makes it rise. So in the upper half we aim beside
        the port until the angle is DIVE_ANGLE, then straight at it.
        @return: The glide angle if it is not good at half the height, so that we go back to the orbit, or None if we
        left supercruise.
        """
        ap = self.ap
        start = time.time()
        ap.ap_ckb('log', "Leaving the orbit to dive to the port")
        ap.set_throttle_0()  # So that the angle hardly changes while we point at the port
        if not self._sca_off(station):
            raise PlanetLandingError("The ship's Supercruise Assist could not be turned off.")
        self._yaw_into_pitch_plane()
        # The nose is along the orbit, so the port is towards the planet: that tells us which way to pitch for steeper
        off = ap.get_compass_target_offset()
        steeper = 1 if off is None or off['pit'] >= 0 else -1
        self._point_without_roll()  # A roll would turn 'steeper' around
        angle = self._read_port_angle()
        if angle is None:
            raise PlanetLandingError("The distance to the port could not be read after turning to it.")
        pos = self._position()
        self._line_up_secs = time.time() - start  # For the next round
        logger.debug(f"Dive: glide angle {angle:.1f} after {self._line_up_secs:.1f} s, steeper is pitch {steeper:+d}")
        ap.set_throttle_50()

        # Low over the planet a big turn would dive steeply (seen in the game). So only correct in the upper half, and
        # fly straight at the port below it.
        half = (pos['Altitude'] if pos else 0) / 2
        checked = False
        aim = 0.0
        end = time.time() + 240
        while self._flag(FlagsSupercruise) and time.time() < end:
            if self._sca_active() and not self._sca_off(station):  # It must not fly us back to the orbit
                raise PlanetLandingError("The ship's Supercruise Assist could not be turned off.")
            pos = self._position()
            high = pos and pos['Altitude'] > max(half, COMMIT_ALTITUDE)
            if high:
                angle = self._port_angle(pos)
                if angle is not None:
                    aim = max(-MAX_AIM, min(MAX_AIM, AIM_GAIN * (angle - DIVE_ANGLE)))
                else:  # Without a reading, ease back to the port: a held aim overshot to 71 degrees (game)
                    aim /= 2
                logger.debug(f"Dive: glide angle {angle}, aiming {aim:.0f} steeper than the port")
                self._steer(max_turn=30, pitch_offset=steeper * aim)
            else:
                if not checked:
                    checked = True
                    angle = self._read_port_angle()
                    if angle is not None and not HALF_MIN_ANGLE <= angle <= HALF_MAX_ANGLE:
                        ap.set_throttle_0()
                        return angle
                # Big turns only above COMMIT_ALTITUDE: with 10 degrees a step the port 43 degrees off was never
                # caught up (game)
                self._steer(max_turn=30 if pos and pos['Altitude'] > COMMIT_ALTITUDE else 10)
            sleep(0.5)
        if self._flag(FlagsSupercruise):
            raise PlanetLandingError("The dive did not reach the glide.")
        return None

    def _read_port_angle(self) -> float | None:
        """ _port_angle(), a few tries: the text may not be readable at once. """
        for _ in range(5):
            angle = self._port_angle(self._position())
            if angle is not None:
                return angle
            sleep(0.5)
        return None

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
                if self._glide_started():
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

    def _port_angle(self, pos) -> float | None:
        """ glide_angle() from the distance to the port in the target panel, if that distance is possible from here:
        at least our altitude, at most altitude and diameter. A misread number gave -90 degrees (seen). """
        if not pos:
            return None
        for way in self.ap_port_distances():
            if pos['Altitude'] * 0.99 <= way <= pos['Altitude'] + 2 * pos['PlanetRadius']:
                return distance_angle(pos, way)
        return None

    def ap_port_distances(self) -> list[float]:
        """ The distances in the target panel in m, from the top. With the module on, the target panel shows two: the first, under the name,
        is the one to the port (line of sight), the one in the DISTANCE row was less than our altitude (seen in the
        game). """
        ap = self.ap
        # The panel sits lower with the module off: then the name and its distance are where the DISTANCE row is
        # with it on (seen). The first distance from the top is the one to the port either way.
        text = "".join(ap.ocr.image_simple_ocr(get_centred_image(ap.scr, 270, 745, 415, 960)) or [])
        logger.debug(f"Target panel: {text}")
        return [float(number.replace(',', '.')) * UNITS[unit] for number, unit in
                re.findall(r'(\d+(?:[.,]\d+)?)(LS|MM|KM|M)(?!/)', text.replace(' ', '').upper())]

    def _yaw_into_pitch_plane(self):
        """ The module rolls the ship so that its top faces the planet. Yaw until the port is straight above or below
        on the compass: then pitching alone turns us to it, in the plane through the centre of the planet, and the
        roll stays known (idea of the user). """
        for _ in range(3):
            off = self.ap.get_compass_target_offset()
            if off is None or abs(off['yaw']) <= 3:
                return
            logger.debug(f"Yawing {off['yaw']:.1f} to bring the port above or below")
            self.ap.ship_control.yaw_right_left(off['yaw'])

    def _point_without_roll(self):
        """ Point at the port with yaw and pitch only, so that the roll the module left us with stays known. """
        for _ in range(6):
            off = self.ap.get_compass_target_offset()
            if off is None:
                return
            if abs(off['yaw']) <= 2 and abs(off['pit']) <= 2 and not off['tar_behind']:
                return
            if abs(off['yaw']) > 2:
                self.ap.ship_control.yaw_right_left(off['yaw'])
            else:
                self.ap.ship_control.pitch_up_down(off['pit'])

    def _steer(self, max_turn: float, pitch_offset: float = 0.0):
        """ One small correction towards the target, or that much pitch beside it. """
        off = self.ap.get_compass_target_offset()
        if off is None or off['tar_behind']:
            return
        want = {'pit': off['pit'] + pitch_offset, 'yaw': off['yaw']}
        for key, turn in (('pit', self.ap.ship_control.pitch_up_down), ('yaw', self.ap.ship_control.yaw_right_left)):
            if abs(want[key]) > 3:
                turn(max(-max_turn, min(max_turn, want[key])))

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
