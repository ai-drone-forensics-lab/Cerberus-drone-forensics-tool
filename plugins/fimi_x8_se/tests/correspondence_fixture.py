"""Deterministic native-counter recordings for correspondence regression tests."""

from types import SimpleNamespace

from plugins.fimi_x8_se.normalization.flight_correspondence import FlightCorrespondence


def fixture(n=50, jumps=False):
    collector = FlightCorrespondence()
    box, app = ("box", "file"), ("app", "file")
    coordinates = [(37.5 + (i % 2) * 3 + (i % 13) * .0001, 127.25)
                   if jumps else (37.5, 127.25) for i in range(n)]
    collector.boxes[box] = [(i / 10, *coordinates[i], {"record": i}) for i in range(n)]
    collector.apps[app] = {
        "heart": [(i / 10, i / 10, {"record": i}) for i in range(n)],
        "position": [(i / 10, *coordinates[i], {"record": i}, i) for i in range(n)],
        "row": {"record_ref": {"session_id": "session"}},
        "group": ("scope", "android", "label"),
    }
    collector.sources = {
        box: {"identity": list(box), "sha256": "a" * 64},
        app: {"identity": list(app), "sha256": "b" * 64},
    }
    anchors = SimpleNamespace(get=lambda row: ({"definition": {"A_ms": 1000}}, None), tolerance=32)
    return collector, anchors
