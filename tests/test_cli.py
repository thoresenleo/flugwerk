from flugwerk.cli import main


def test_help_runs(capsys):
    assert main([]) == 0
    assert "doctor" in capsys.readouterr().out


def test_orbit_bad_numbers_give_german_message(capsys):
    assert main(["orbit", "modell.3dm", "--duration", "lang"]) == 2
    assert "--duration needs a number" in capsys.readouterr().out
    assert main(["orbit", "modell.3dm", "--focal-length", "50"]) == 2
    assert "between 24 and 35" in capsys.readouterr().out


def test_orbit_missing_file(capsys, tmp_path):
    assert main(["orbit", str(tmp_path / "fehlt.3dm")]) == 1
    assert "File not found" in capsys.readouterr().out


def test_approach_rejects_bad_options(capsys):
    # --from oben ist keine Himmelsrichtung: gilt als Ebene „oben“ und wird erst nach dem
    # Vorbereiten geprüft (die Ebenen kennt man erst dann). Das testet test_jobs.
    assert main(["approach", "modell.3dm", "--end-distance", "0"]) == 2
    assert "--end-distance must be greater than 0" in capsys.readouterr().out


def test_rise_rejects_invalid_end_height(capsys):
    assert main(["rise", "modell.3dm", "--end-height", "eye"]) == 2
    assert "--end-height must be elevated or bird" in capsys.readouterr().out
