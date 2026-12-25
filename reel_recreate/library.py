"""Extra templates of your own, shown below the reels.

my-library.json in the data folder names a catalogue: {"catalogue": "path to a JSON file"}.
Nothing is copied or changed; the list only points at the files.
"""
import json
from pathlib import Path


def groups(data):
    """[{"name", "templates": [{"name", "seconds", "clips", "cover", "formats": [{"id", "label", "aspect", "preview", "project", "timeline"}]}]}]"""
    try:
        catalogue = Path(json.loads((Path(data) / "my-library.json").read_text("utf-8"))["catalogue"])
        found = json.loads(catalogue.read_text("utf-8"))["categories"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    out = []
    for g in found:
        rows = []
        for t in g["templates"]:
            formats = [{"id": f["id"], "label": f.get("label", ""), "aspect": f.get("aspect", ""), "project": Path(f["project"]), "timeline": f["sequence"],
                        "preview": next((p for p in (catalogue.parent / f.get("preview_asset", "-"), Path(f.get("preview", "-"))) if p.is_file()), None)}
                       for f in t.get("formats") or [t] if Path(f["project"]).is_file()]
            if formats:
                rows.append({"name": t["name"], "seconds": t.get("seconds"), "clips": t.get("slots"), "cover": catalogue.parent / t.get("poster", "-"), "formats": formats})
        if rows:
            out.append({"name": g["name"], "templates": rows})
    return out


def find(data, wanted):
    """(template, format) of one format id, or None."""
    return next(((t, f) for g in groups(data) for t in g["templates"] for f in t["formats"] if f["id"] == wanted), None)
