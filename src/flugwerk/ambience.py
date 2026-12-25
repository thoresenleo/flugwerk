"""Naturgeräusche zum Kameraflug: path.json + Modell -> ambience.wav (Stereo, 48 kHz).

Keine Musik, sondern was man an dem Ort hören würde: überall leiser Wind, Blätterrauschen und
Vögel bei Pflanzen, leises Plätschern bei Wasser, abends Grillen. Wie laut etwas ist, hängt in
jedem Moment davon ab, wie nah die Kamera daran ist und auf welcher Seite es liegt.

Alle Klänge werden berechnet (gefiltertes Rauschen und kurze Töne). Es gibt keine
Aufnahmen, also auch keine fremden Lizenzen. Gleicher Flug = gleiche Datei (fester Zufall).

Beispiel:
    from flugwerk.ambience import write_ambience
    write_ambience(Path("jobs/20261218-101500_Haus"), mood="day")   # -> .../ambience.wav
"""

from __future__ import annotations

import json
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from flugwerk.analysis import AnalysisError, Model, load_model
from flugwerk.materials import category_for_layer

AMBIENCE_WAV = "ambience.wav"
RATE = 48_000
CONTROL_HZ = 10  # so oft je Sekunde werden Abstand und Richtung neu berechnet
SAMPLE_POINTS = 1500  # Punkte je Gruppe auf den Flächen, für den Abstand zur Kamera

# Abstand (m), bei dem ein Klang auf die Hälfte gefallen ist
HALF_DISTANCE_M = {"wasser": 18.0, "vegetation": 25.0}
FALLOFF = 1.4  # sanfter als in echt (2), sonst ist ein Flug aus der Luft fast stumm
# Pegel (RMS) der Klänge direkt an der Quelle. Eigene Wahl, nach Gehör zu ändern.
LEVEL = {"wind": 0.007, "leaves": 0.022, "water": 0.045, "birds": 0.030, "crickets": 0.012}
BIRDS_FAR = 0.25  # auch ohne Pflanzen im Modell singt tagsüber in der Ferne etwas
LOUDNESS = 0.028  # Gesamtpegel (RMS, etwa -31 dBFS): Hintergrund, Platz für einen Sprecher
PEAK = 0.5  # -6 dBFS: nie lauter
FADE_S = 1.0  # weich ein- und ausblenden
MAX_PAN = 0.65  # nie ganz auf ein Ohr


class AmbienceError(ValueError):
    """Der Ton konnte nicht erzeugt werden."""


@dataclass(frozen=True)
class Mix:
    """Lautstärke (0 bis 1) und Seite (-1 links, 1 rechts) über die Zeit, CONTROL_HZ je s."""

    gain: np.ndarray
    pan: np.ndarray


def write_ambience(job_dir: Path, mood: str = "day", frames: tuple[int, int] | None = None) -> Path:
    """Schreibt job_dir/ambience.wav passend zu path.json. frames=(1, 30): nur dieser Teil."""
    job_dir = Path(job_dir)
    try:
        path = json.loads((job_dir / "path.json").read_text(encoding="utf-8"))
        model = load_model(job_dir)
    except (OSError, ValueError, AnalysisError) as exc:
        raise AmbienceError(f"The sound needs path.json and the prepared model: {exc}") from exc
    first, last = frames or (1, int(path["frames"]))
    audio = render_ambience(model, path, mood)
    start, stop = (round(f * RATE / path["fps"]) for f in (first - 1, last))
    audio = _fade(audio[:, start:stop].copy())
    target = job_dir / AMBIENCE_WAV
    target.unlink(missing_ok=True)  # könnte eine Verknüpfung sein: nie durch sie schreiben
    with open(target, "xb") as file, wave.open(file, "wb") as out:
        out.setnchannels(2)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes((audio.T * 32767).round().astype("<i2").tobytes())
    return target


def render_ambience(model: Model, path: dict, mood: str = "day") -> np.ndarray:
    """Stereo-Ton als Array (2, Samples), Werte -1 bis 1, für den ganzen Flug."""
    seconds = path["frames"] / path["fps"]
    count = round(seconds * RATE)
    rng = np.random.default_rng(20261225)
    gusts = _slow_random(rng, count, 0.12, 0.45, 1.0)  # Böen: Wind und Blätter gemeinsam
    out = np.zeros((2, count))

    wind = _unit(_noise(rng, count, 60, 500, slope=1.0)) * gusts
    width = _unit(_noise(rng, count, 80, 700, slope=1.0)) * gusts
    out += LEVEL["wind"] * np.stack([wind + 0.5 * width, wind - 0.5 * width])

    plants = mix_for(model, path, "vegetation")
    if plants is not None:
        leaves = _unit(_noise(rng, count, 1200, 7000, slope=0.7)) * gusts**2
        out += LEVEL["leaves"] * _place(leaves, plants)
    water = mix_for(model, path, "wasser")
    if water is not None:
        out += LEVEL["water"] * _place(_water(rng, count), water)

    steps = _steps(path)
    near = plants.gain if plants is not None else np.zeros(steps)
    if mood == "evening":
        level = np.maximum(near, 0.4)
        out += LEVEL["crickets"] * _place(_crickets(rng, count), Mix(level, np.zeros(steps)))
    else:
        for side in (-0.6, 0.5):  # zwei Vögel, einer antwortet dem anderen
            level = np.maximum(near, BIRDS_FAR)
            out += LEVEL["birds"] * _place(_birds(rng, count), Mix(level, np.full(steps, side)))

    out *= LOUDNESS / max(float(np.sqrt(np.mean(out**2))), 1e-12)
    peak = float(np.abs(out).max(initial=0.0))
    return out * (PEAK / peak) if peak > PEAK else out


# ---------------------------------------------------------------------------
# Wo ist die Kamera?
# ---------------------------------------------------------------------------


def mix_for(model: Model, path: dict, category: str) -> Mix | None:
    """Lautstärke und Seite einer Materialgruppe (wasser, vegetation) entlang des Flugs."""
    points = _points_on(model, category)
    if points is None:
        return None
    cameras = path["camera"]
    picks = np.linspace(0, len(cameras) - 1, _steps(path)).round().astype(int)
    here = np.array([cameras[i]["location"] for i in picks], dtype=float)
    look = np.array([cameras[i]["look_at"] for i in picks], dtype=float) - here
    offsets = points[None, :, :] - here[:, None, :]
    distances = np.linalg.norm(offsets, axis=2)
    nearest = distances.argmin(axis=1)
    rows = np.arange(len(here))
    distance = distances[rows, nearest]
    gain = 1.0 / (1.0 + (distance / HALF_DISTANCE_M[category]) ** FALLOFF)

    # rechts von der Blickrichtung = (vy, -vx). Dicht an der Quelle hört man sie überall.
    right = np.stack([look[:, 1], -look[:, 0]], axis=1)
    right /= np.maximum(np.linalg.norm(right, axis=1, keepdims=True), 1e-9)
    side = (offsets[rows, nearest][:, :2] * right).sum(axis=1) / np.maximum(distance, 1e-9)
    side *= np.clip(distance / 6.0, 0.0, 1.0)
    return Mix(_smooth(gain), _smooth(side * MAX_PAN))


def _points_on(model: Model, category: str) -> np.ndarray | None:
    """Gleichmäßig verteilte Punkte auf allen Flächen der Gruppe (große Flächen: mehr)."""
    wanted = [i for i, layer in enumerate(model.layers)
              if category_for_layer(layer["path"]) == category]  # fmt: skip
    faces = model.faces[np.isin(model.face_layer, wanted)]
    if not len(faces):
        return None
    a, b, c = (model.vertices[faces[:, k]] for k in range(3))
    areas = np.linalg.norm(np.cross(b - a, c - a), axis=1)
    if areas.sum() <= 0:
        return None
    rng = np.random.default_rng(1)
    chosen = rng.choice(len(faces), SAMPLE_POINTS, p=areas / areas.sum())
    u, v = rng.random((2, SAMPLE_POINTS, 1))
    flip = u + v > 1
    u, v = np.where(flip, 1 - u, u), np.where(flip, 1 - v, v)
    return a[chosen] + u * (b - a)[chosen] + v * (c - a)[chosen]


def _steps(path: dict) -> int:
    return max(2, round(path["frames"] / path["fps"] * CONTROL_HZ) + 1)


def _smooth(values: np.ndarray, seconds: float = 0.8) -> np.ndarray:
    """Weich machen, damit ein harter Schnitt im Film nicht als Sprung im Ton zu hören ist."""
    size = max(1, round(seconds * CONTROL_HZ)) | 1
    kernel = np.hanning(size + 2)[1:-1]
    padded = np.pad(values, size // 2, mode="edge")
    return np.convolve(padded, kernel / kernel.sum(), mode="valid")


def _place(mono: np.ndarray, mix: Mix) -> np.ndarray:
    """Mono -> Stereo mit Lautstärke und Seite über die Zeit (gleiche Leistung je Seite)."""
    time = np.linspace(0, 1, len(mono))
    grid = np.linspace(0, 1, len(mix.gain))
    angle = (np.interp(time, grid, mix.pan) + 1) * np.pi / 4
    signal = mono * np.interp(time, grid, mix.gain)
    return np.stack([signal * np.cos(angle), signal * np.sin(angle)]) * np.sqrt(2)


# ---------------------------------------------------------------------------
# Klänge
# ---------------------------------------------------------------------------


def _noise(rng, count: int, low: float, high: float, slope: float = 0.0) -> np.ndarray:
    """Rauschen zwischen low und high Hz mit weichen Rändern; slope 1 = nach oben leiser."""
    spectrum = np.fft.rfft(rng.standard_normal(count))
    freq = np.maximum(np.fft.rfftfreq(count, 1 / RATE), 1.0)
    shape = 1 / (1 + (low / freq) ** 4) / (1 + (freq / high) ** 4) * (low / freq) ** slope
    return np.fft.irfft(spectrum * shape, count)


def _unit(signal: np.ndarray) -> np.ndarray:
    """Auf RMS 1 bringen."""
    return signal / max(float(np.sqrt(np.mean(signal**2))), 1e-12)


def _slow_random(rng, count: int, hz: float, low: float, high: float) -> np.ndarray:
    """Langsam wandernder Wert zwischen low und high, etwa hz Richtungswechsel je Sekunde."""
    knots = max(4, int(count / RATE * hz * 2) + 4)
    fine = np.linspace(0, knots - 1, count)
    values = rng.random(knots)
    base = fine.astype(int).clip(0, knots - 2)
    t = fine - base
    t = t * t * (3 - 2 * t)
    return low + (high - low) * (values[base] * (1 - t) + values[base + 1] * t)


def _water(rng, count: int) -> np.ndarray:
    """Leises Plätschern: bewegtes Rauschen und viele kleine Blasen."""
    bed = _unit(_noise(rng, count, 350, 1800, slope=0.5)) * _slow_random(rng, count, 1.6, 0.25, 1.0)
    drops = np.zeros(count)
    for start in rng.integers(0, count, int(count / RATE * 9)):
        length = int(RATE * rng.uniform(0.03, 0.09))
        t = np.arange(min(length, count - start)) / RATE
        pitch = rng.uniform(450, 1500)
        # Blase: der Ton steigt beim Ausklingen leicht an
        tone = np.sin(2 * np.pi * pitch * t * (1 + 3 * t)) * np.exp(-t * rng.uniform(45, 90))
        drops[start : start + len(t)] += tone * np.minimum(t * 900, 1) * rng.uniform(0.2, 1.0)
    return _unit(bed + 1.3 * drops)


def _birds(rng, count: int) -> np.ndarray:
    """Ein Vogel: kurze Strophen aus Pfeiftönen mit Pausen dazwischen."""
    song = np.zeros(count)
    base = rng.uniform(2600, 4200)
    # eine feste Strophe je Vogel, die er leicht verändert wiederholt
    phrase = [(rng.uniform(0.05, 0.16), rng.uniform(0.8, 1.45), rng.uniform(0.8, 1.45))
              for _ in range(rng.integers(3, 7))]  # fmt: skip
    position = rng.uniform(0.5, 3.0)
    while position < count / RATE - 1.5:
        loud = rng.uniform(0.4, 1.0)
        for length, begin, end in phrase[: rng.integers(2, len(phrase) + 1)]:
            t = np.linspace(0, 1, int(length * RATE))
            pitch = base * (begin + (end - begin) * t) * (1 + 0.012 * np.sin(2 * np.pi * 5 * t))
            tone = np.sin(2 * np.pi * np.cumsum(pitch) / RATE) * np.sin(np.pi * t) ** 1.5
            start = int(position * RATE)
            piece = tone[: count - start]
            song[start : start + len(piece)] += loud * piece
            position += length + rng.uniform(0.03, 0.09)
        position += rng.uniform(2.5, 6.5)
    # Nachhall im Freien: kurz und leise, rückt den Vogel in die Ferne
    tail = rng.standard_normal(int(0.5 * RATE)) * np.exp(-np.linspace(0, 7, int(0.5 * RATE)))
    size = 2 ** int(np.ceil(np.log2(count + len(tail))))
    echo = np.fft.irfft(np.fft.rfft(song, size) * np.fft.rfft(tail, size), size)[:count]
    level = max(float(np.abs(echo).max(initial=0)), 1e-12)
    return song + 0.35 * echo / level


def _crickets(rng, count: int) -> np.ndarray:
    """Grillen am Abend: hoher Ton in schnellen Pulsen, mehrere Tiere übereinander."""
    t = np.arange(count) / RATE
    total = np.zeros(count)
    for _ in range(4):
        pitch, pulse = rng.uniform(3900, 4700), rng.uniform(22, 32)
        chirp = np.clip(np.sin(2 * np.pi * pulse * t + rng.uniform(0, 6)), 0, 1) ** 2
        groups = _slow_random(rng, count, 0.6, -0.6, 1.0).clip(0)
        total += np.sin(2 * np.pi * pitch * t) * chirp * groups
    return _unit(total)


def _fade(audio: np.ndarray) -> np.ndarray:
    size = min(int(FADE_S * RATE), audio.shape[1] // 4)
    if size > 1:
        ramp = np.sin(np.linspace(0, np.pi / 2, size)) ** 2
        audio[:, :size] *= ramp
        audio[:, -size:] *= ramp[::-1]
    return audio
