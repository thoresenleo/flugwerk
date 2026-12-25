"""Naturgeräusche (ambience.py): Abstand, Seite, Länge und eine gültige WAV-Datei."""

import json
import wave

import numpy as np
import pytest

from flugwerk import ambience
from flugwerk.analysis import Model


def square(x: float, y: float, size: float = 4.0) -> np.ndarray:
    return np.array([[x, y, 0], [x + size, y, 0], [x + size, y + size, 0], [x, y + size, 0]], float)


def model_with(**places: tuple[float, float]) -> Model:
    vertices, faces, face_layer, layers = [], [], [], []
    for index, (name, (x, y)) in enumerate(places.items()):
        start = 4 * index
        vertices.append(square(x, y))
        faces += [[start, start + 1, start + 2], [start, start + 2, start + 3]]
        face_layer += [index, index]
        layers.append({"path": f"Umgebung::{name}"})
    points = np.concatenate(vertices)
    return Model(
        points, np.array(faces), np.array(face_layer), layers, points.min(0), points.max(0)
    )


def flight(start, end, seconds: float = 4.0, look=(0.0, 1.0, 0.0)) -> dict:
    frames = round(seconds * 25)
    points = np.linspace(start, end, frames)
    camera = [{"frame": i + 1, "location": p.tolist(), "look_at": (p + look).tolist()}
              for i, p in enumerate(points)]  # fmt: skip
    return {"format": 1, "fps": 25, "frames": frames, "camera": camera}


def test_water_gets_louder_when_the_camera_comes_closer():
    mix = ambience.mix_for(model_with(Wasser=(0, 60)), flight((2, 0, 2), (2, 55, 2)), "wasser")
    assert np.all(np.diff(mix.gain) > -1e-9)
    assert mix.gain[-1] > 5 * mix.gain[0]


def test_side_follows_the_viewing_direction():
    model = model_with(Teich=(20, 0))  # östlich der Kamera
    north = ambience.mix_for(model, flight((0, 0, 2), (0, 0.1, 2), look=(0, 1, 0)), "wasser")
    south = ambience.mix_for(model, flight((0, 0, 2), (0, 0.1, 2), look=(0, -1, 0)), "wasser")
    assert north.pan.min() > 0.4  # rechts
    assert south.pan.max() < -0.4  # links
    assert np.abs(north.pan).max() <= ambience.MAX_PAN + 1e-9


def test_missing_group_is_silent_and_building_is_no_water():
    model = model_with(Seepark=(0, 0))  # Name mit "See", aber kein Wasser
    assert ambience.mix_for(model, flight((0, 0, 2), (0, 5, 2)), "wasser") is None


@pytest.mark.parametrize("mood", ["day", "evening"])
def test_sound_is_quiet_stereo_and_repeatable(mood):
    model, path = model_with(Wasser=(0, 10), Baum=(10, 0)), flight((0, 0, 2), (5, 5, 2))
    audio = ambience.render_ambience(model, path, mood)
    assert audio.shape == (2, 4 * ambience.RATE)
    assert np.isfinite(audio).all()
    assert np.abs(audio).max() <= ambience.PEAK + 1e-9
    assert np.sqrt(np.mean(audio**2)) > 0.003  # nicht stumm
    assert not np.allclose(audio[0], audio[1])
    np.testing.assert_array_equal(audio, ambience.render_ambience(model, path, mood))


def test_wav_has_the_length_of_the_frame_range(tmp_path, monkeypatch):
    path = flight((0, 0, 2), (0, 5, 2))
    (tmp_path / "path.json").write_text(json.dumps(path), encoding="utf-8")
    monkeypatch.setattr(ambience, "load_model", lambda job: model_with(Wasser=(0, 10)))
    for frames, seconds in ((None, 4.0), ((26, 75), 2.0)):
        file = ambience.write_ambience(tmp_path, frames=frames)
        with wave.open(str(file)) as sound:
            assert (sound.getnchannels(), sound.getframerate()) == (2, ambience.RATE)
            assert sound.getnframes() == seconds * ambience.RATE
            samples = np.frombuffer(sound.readframes(10), "<i2")
        assert np.abs(samples).max() < 50  # blendet ein, kein Knacken


def test_missing_job_gives_a_clear_error(tmp_path):
    with pytest.raises(ambience.AmbienceError, match="path.json"):
        ambience.write_ambience(tmp_path)
