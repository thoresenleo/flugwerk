# -*- coding: utf-8 -*-
"""Flugwerk-Knopf für Rhino (T-040): ein Klick -> Video vom offenen Modell.

Läuft IN Rhino (Rhino 7 und 8), gestartet über einen Knopf oder Alias mit dem Makro
    ! _-RunPythonScript "C:\\...\\Flugwerk\\rhino\\flugwerk_knopf.py"
(das Makro mit dem richtigen Pfad gibt rhino-knopf-einrichten.cmd aus).

Was passiert:
1. Ziel bestimmen: Ist etwas ausgewählt, ist seine Ebene das Ziel; sonst das ganze Modell.
2. Nachfragen (ein Video dauert Minuten).
3. Eine KOPIE des Modells mit Render-Meshes nach Flugwerk/jobs/_rhino/ schreiben. Ohne
   Render-Meshes sieht Blender nur leere Flächen ("Save Small"). Die Originaldatei bleibt:
   Die Kopie ändert weder ihren Pfad noch ihren Namen in Rhino.
4. Ein Konsolenfenster mit `python -m flugwerk.knopf` starten. Es zeigt den Fortschritt und
   öffnet am Ende das Video. Rhino bleibt währenddessen benutzbar.

Der Code ist absichtlich ohne f-Strings und pathlib geschrieben: Rhino 7 hat nur IronPython 2.7.
Die Teile ohne Rhino (Zielwahl, Dateiname, Befehlszeile) sind eigene Funktionen und werden in
tests/test_rhino_knopf.py ohne Rhino getestet.
"""

from __future__ import print_function

import datetime
import ntpath
import os
import re

KNOPF_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(KNOPF_DIR)
COPY_DIR = os.path.join(PROJECT_DIR, "jobs", "_rhino")
TITLE = "Flugwerk"


# --- Teile ohne Rhino (getestet) -------------------------------------------------------


def choose_target(layer_paths):
    """Ebenen der ausgewählten Objekte -> Ziel. None = ganzes Modell, Liste = nachfragen.

    ["Haus::Dach"] -> "Haus::Dach"; [] -> None; ["Dach", "Glas"] -> ["Dach", "Glas"].
    """
    unique = sorted(set(layer_paths))
    if not unique:
        return None
    if len(unique) == 1:
        return unique[0]
    return unique


def copy_path(copy_dir, document_name, now):
    """Wohin die Kopie kommt: ein Ordner je Klick, darin der Modellname.

    'Seepark Entwurf.3dm' -> <copy_dir>/20261219-190000/Seepark_Entwurf.3dm. Der Auftrag heißt
    dann nach dem Modell (jobs/<Zeit>_Seepark_Entwurf), ohne zweiten Zeitstempel.
    """
    base = os.path.splitext(document_name or "")[0] or "unbenannt"
    base = re.sub(r"[^\w\-]+", "_", base, flags=re.UNICODE).strip("_") or "unbenannt"
    return os.path.join(copy_dir, now.strftime("%Y%m%d-%H%M%S"), base + ".3dm")


def quote(argument):
    """Ein Argument für die Windows-Befehlszeile (Leerzeichen und Anführungszeichen)."""
    if argument and not re.search(r'[\s"]', argument):
        return argument
    return '"' + argument.replace('"', '\\"') + '"'


def launcher_arguments(project_dir, model_copy, target):
    """Argumente für uv: startet den Flugwerk-Ablauf im Projekt mit der Kopie."""
    args = ["run", "--directory", project_dir, "python", "-m", "flugwerk.knopf", model_copy]
    if target:
        args += ["--target", target]
    return " ".join(quote(a) for a in args)


def find_uv(environ, exists):
    """uv suchen: erst im Suchpfad, dann am üblichen Ort (Rhino hat oft einen kürzeren PATH)."""
    # ntpath statt os.path: Der Knopf ist nur für Windows, so läuft der Test auch auf Linux und Mac
    for folder in environ.get("PATH", "").split(ntpath.pathsep):
        candidate = ntpath.join(folder.strip('"'), "uv.exe")
        if folder and exists(candidate):
            return candidate
    home = environ.get("USERPROFILE", "")
    candidate = ntpath.join(home, ".local", "bin", "uv.exe")
    return candidate if home and exists(candidate) else None


# --- Teile mit Rhino -------------------------------------------------------------------


def selected_layers(doc):
    return [
        doc.Layers[obj.Attributes.LayerIndex].FullPath
        for obj in doc.Objects.GetSelectedObjects(False, False)
    ]


def ensure_render_meshes(doc):
    """Für alle Objekte (auch in Blöcken) Render-Meshes anlegen, falls noch keine da sind."""
    from System.Collections.Generic import List

    import Rhino

    objects = List[Rhino.DocObjects.RhinoObject]()  # .NET-Liste: so verlangt es RhinoCommon
    for obj in doc.Objects:
        objects.Add(obj)
    for definition in doc.InstanceDefinitions:
        if definition is not None and not definition.IsDeleted:
            for obj in definition.GetObjects():
                objects.Add(obj)
    Rhino.DocObjects.RhinoObject.GetRenderMeshes(objects, True, False)  # True: fehlende anlegen


def write_copy(doc, path):
    import Rhino

    options = Rhino.FileIO.FileWriteOptions()
    options.IncludeRenderMeshes = True  # das Wichtigste: Blender braucht die Meshes
    options.SuppressAllInput = True
    options.UpdateDocumentPath = False  # Rhino arbeitet weiter mit dem Original
    options.IncludePreviewImage = False
    options.IncludeHistory = False
    return doc.WriteFile(path, options) and os.path.isfile(path)


def start_console(uv, arguments):
    import System

    info = System.Diagnostics.ProcessStartInfo(uv, arguments)
    info.UseShellExecute = True  # eigenes Konsolenfenster mit dem Fortschritt
    info.WorkingDirectory = PROJECT_DIR
    System.Diagnostics.Process.Start(info)


def main():
    import rhinoscriptsyntax as rs

    import Rhino

    doc = Rhino.RhinoDoc.ActiveDoc
    if doc is None or not list(doc.Objects):
        rs.MessageBox("The model is empty. Model something first, then start Flugwerk.", 48, TITLE)
        return
    if not os.path.isfile(os.path.join(PROJECT_DIR, "pyproject.toml")):
        rs.MessageBox("Flugwerk folder not found: " + PROJECT_DIR, 16, TITLE)
        return
    uv = find_uv(os.environ, os.path.isfile)
    if uv is None:
        rs.MessageBox("uv not found. Run setup.cmd in the Flugwerk folder first.", 16, TITLE)
        return

    target = choose_target(selected_layers(doc))
    if isinstance(target, list):
        target = rs.ListBox(
            target, "Several layers selected. Which one should the camera fly around?", TITLE
        )
        if target is None:
            return
    what = "the layer '{0}'".format(target) if target else "the whole model"
    question = (
        "Flugwerk makes a video around {0} (orbit, 20 seconds).\n\n"
        "This takes a few minutes. Keep the laptop plugged in. Rhino stays usable.\n"
        "Tip: select an object first, then Flugwerk flies around its layer.\n\n"
        "Start?"
    ).format(what)
    if rs.MessageBox(question, 1 | 32, TITLE) != 1:  # 1 = OK
        return

    copy = copy_path(COPY_DIR, doc.Name, datetime.datetime.now())
    if not os.path.isdir(os.path.dirname(copy)):
        os.makedirs(os.path.dirname(copy))
    print("Flugwerk: creating render meshes and writing the copy ...")
    ensure_render_meshes(doc)
    if not write_copy(doc, copy):
        rs.MessageBox("The copy could not be written:\n" + copy, 16, TITLE)
        return
    start_console(uv, launcher_arguments(PROJECT_DIR, copy, target))
    print("Flugwerk is running in its own window. Copy: " + copy)


if __name__ == "__main__":
    main()
