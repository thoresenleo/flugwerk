"""Weiche Verbindung zweier Kamera-Posen, ohne Blender."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from flugwerk.path import EASE_FRACTION, ease_profile, sampled_path
from flugwerk.shots import MAX_TURN_DEG_S

MIN_BLEND_S = 1.0  # Auch ohne Drehung bleibt Zeit zum Anfahren und Abbremsen.
MAX_BLEND_ACCEL_M_S2 = 8.0  # Höchstens 0,32 m/s Tempowechsel pro Bild bei 25 fps.


@dataclass(frozen=True)
class Transition:
    start: dict
    end: dict
    start_view: np.ndarray  # Blickrichtung in Azimut, Neigung und Abstand zum Blickpunkt
    view_change: np.ndarray

    @classmethod
    def between(cls, start: dict, end: dict) -> Transition:
        def view(entry: dict) -> np.ndarray:
            x, y, z = np.asarray(entry["look_at"]) - entry["location"]
            return np.array(
                [math.atan2(y, x), math.atan2(z, math.hypot(x, y)), math.hypot(x, y, z)]
            )

        origin = view(start)
        change = view(end) - origin
        # Kürzeste Drehung in der Horizontalen, auch über die Grenze bei ±180°.
        change[0] = (change[0] + math.pi) % (2 * math.pi) - math.pi
        return cls(start, end, origin, change)

    def required_frames(self, fps: int, *, speed_limit: float = math.inf) -> int | float:
        """Benötigte Zusatzbilder, ohne die beiden Bilder der angrenzenden Szenen."""
        if (
            self.start["location"] == self.end["location"]
            and self.start["look_at"] == self.end["look_at"]
        ):
            return 0
        # Die Länge im Azimut-/Neigungsraum ist eine obere Schranke für den Drehwinkel.
        # Reserve von 0,1 °/s für die gerundeten Koordinaten in path.json.
        degrees = math.degrees(math.hypot(*self.view_change[:2]))
        by_turn = degrees / ((MAX_TURN_DEG_S - 0.1) * (1 - EASE_FRACTION))
        # Die Steigung von smootherstep ist maximal 15/8. Das Spitzentempo ist
        # Weg / ((1 - ease) * Dauer), und jede Rampe dauert ease * Dauer.
        distance = math.dist(self.start["location"], self.end["location"])
        by_acceleration = math.sqrt(
            distance * (15 / 8) / (MAX_BLEND_ACCEL_M_S2 * EASE_FRACTION * (1 - EASE_FRACTION))
        )
        if distance > 0 and speed_limit <= 0:
            return math.inf
        by_speed = distance / ((1 - EASE_FRACTION) * speed_limit) if distance else 0
        return math.ceil(max(by_turn, by_acceleration, by_speed, MIN_BLEND_S) * fps) - 1

    def path(self, extra_frames: int, fps: int, focal_length_mm: float) -> dict:
        # Wie die Szenen halten auch Position und Blick am Ende der Rampen kurz inne.
        # Dadurch sind an beiden Nähten die Ableitungen null, auch bei anderer Fahrtrichtung.
        progress = ease_profile(extra_frames + 2)[:, None]
        start, end = np.array([self.start["location"], self.end["location"]])
        loc = start + progress * (end - start)
        yaw, pitch, focus = (self.start_view + progress * self.view_change).T
        direction = np.column_stack(
            [np.cos(yaw) * np.cos(pitch), np.sin(yaw) * np.cos(pitch), np.sin(pitch)]
        )
        path = sampled_path(
            loc, loc + focus[:, None] * direction, fps=fps, focal_length_mm=focal_length_mm
        )
        # Dieselben gerundeten Posen wie in den Szenen, ohne doppelte Bilder beim Einfügen.
        path["camera"][0] = {**self.start, "frame": 1}
        path["camera"][-1] = {**self.end, "frame": extra_frames + 2}
        return path
