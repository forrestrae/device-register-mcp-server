"""The server serves a regenerated data JSON on the next request, without a restart.

Each test copies a device or specification folder to a temporary directory, starts the
server on the copy in a subprocess, edits the copy's files between tool calls, and
checks what the next call returns.
"""

import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC_FIXTURE = ROOT / "tests" / "fixtures" / "spec_example" / "specification.json"
BQ25798 = ROOT / "devices" / "bq25798" / "device.json"
TPS25751 = ROOT / "devices" / "tps25751" / "device.json"

# Helpers available to every probe: rewrite a file and move its modification time
# forward, so the change is seen even on a file system with coarse timestamps.
PRELUDE = textwrap.dedent("""
    import json, os, sys
    from pathlib import Path
    import server

    def touch(path):
        st = path.stat()
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))

    def write(path, text):
        path.write_text(text)
        touch(path)

    def edit(path, change):
        data = json.loads(path.read_text())
        change(data)
        write(path, json.dumps(data, indent=2))
""")


def _copy(manifest: Path, dst: Path) -> Path:
    shutil.copytree(manifest.parent, dst, ignore=shutil.ignore_patterns("docs", "__pycache__"))
    return dst / manifest.name


def _run(manifest: Path, body: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, DEVICE_CONFIG=str(manifest))
    code = PRELUDE + textwrap.dedent(body)
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True)


def _results(run: subprocess.CompletedProcess) -> dict:
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout.strip().splitlines()[-1])


def test_specification_data_is_reloaded_on_change(tmp_path):
    manifest = _copy(SPEC_FIXTURE, tmp_path / "spec")
    run = _run(manifest, """
        path = server.REGISTERS_PATH
        out = {"before": server.get_register("2.9"), "count_before": server.list_registers()}
        def rename(d):
            obj = next(o for o in d["registers"] if o["table"] == "2.9")
            obj["description"] = "Reloaded description."
            d["registers"] = [o for o in d["registers"] if o["table"] != "3.1"]
        edit(path, rename)
        out["after"] = server.get_register("2.9")
        out["count_after"] = server.list_registers()
        out["gone"] = server.get_register("3.1")
        print(json.dumps(out))
    """)
    found = _results(run)
    assert "Reloaded description." not in found["before"]
    assert "Reloaded description." in found["after"]
    assert "(3)" in found["count_before"] and "(2)" in found["count_after"]
    assert "not found" in found["gone"]
    assert "Reloaded 2 data objects" in run.stderr


def test_unreadable_data_keeps_the_earlier_data_until_it_is_fixed(tmp_path):
    manifest = _copy(SPEC_FIXTURE, tmp_path / "spec")
    run = _run(manifest, """
        path = server.REGISTERS_PATH
        good = path.read_text()
        out = {"before": server.get_register("2.9")}
        write(path, good[: len(good) // 2])  # a half-written file
        out["broken"] = server.get_register("2.9")
        out["broken_again"] = server.list_registers()
        d = json.loads(good)
        next(o for o in d["registers"] if o["table"] == "2.9")["description"] = "Fixed description."
        write(path, json.dumps(d))
        out["fixed"] = server.get_register("2.9")
        print(json.dumps(out))
    """)
    found = _results(run)
    assert found["broken"] == found["before"]
    assert "(3)" in found["broken_again"]
    assert "Fixed description." in found["fixed"]
    # One warning for the broken file, not one per request.
    assert run.stderr.count("still serving the data loaded earlier") == 1


def test_data_of_the_wrong_kind_is_not_served(tmp_path):
    """Data whose entries lack the manifest kind's identity key keeps the earlier data."""
    manifest = _copy(SPEC_FIXTURE, tmp_path / "spec")
    run = _run(manifest, """
        path = server.REGISTERS_PATH
        out = {"before": server.list_registers()}
        def strip_tables(d):
            for o in d["registers"]:
                del o["table"]
        edit(path, strip_tables)
        out["after"] = server.list_registers()
        print(json.dumps(out))
    """)
    found = _results(run)
    assert found["after"] == found["before"]
    assert "disagree" in run.stderr and "still serving the data loaded earlier" in run.stderr


def test_unchanged_files_are_not_reloaded(tmp_path):
    manifest = _copy(SPEC_FIXTURE, tmp_path / "spec")
    run = _run(manifest, """
        out = [server.get_register("2.9"), server.search_register("Widget"), server.list_registers()]
        print(json.dumps(out))
    """)
    _results(run)
    assert "Reloaded" not in run.stderr


def test_device_registers_are_reloaded_on_change(tmp_path):
    manifest = _copy(BQ25798, tmp_path / "bq")
    run = _run(manifest, """
        path = server.REGISTERS_PATH
        name = json.loads(path.read_text())["registers"][0]["name"]
        out = {"before": server.get_register(name)}
        def describe(d):
            d["registers"][0]["description"] = "Reloaded register description."
        edit(path, describe)
        out["after"] = server.get_register(name)
        out["resource"] = server.register_resource(name)
        print(json.dumps(out))
    """)
    found = _results(run)
    assert "Reloaded register description." not in found["before"]
    assert "Reloaded register description." in found["after"]
    assert "Reloaded register description." in found["resource"]


def test_device_watches_the_specification_its_links_read(tmp_path):
    manifest = _copy(TPS25751, tmp_path / "tps")
    run = _run(manifest, """
        print(json.dumps([str(p) for p in server.watched_paths()]))
    """)
    watched = _results(run)
    spec = ROOT / "specifications" / "USB_PD"
    assert str(manifest.parent / "spec_refs.json") in watched
    assert str(spec / "specification.json") in watched
    assert str(spec / "usb_pd_objects_extracted.json") in watched


def test_device_links_are_reloaded_when_spec_refs_changes(tmp_path):
    manifest = _copy(TPS25751, tmp_path / "tps")
    run = _run(manifest, """
        refs = server._MANIFEST_DIR / "spec_refs.json"
        out = {"before": server.search_register("0x77")}
        write(refs, "{")  # unreadable: the earlier links stay
        out["broken"] = server.search_register("0x77")
        refs.unlink()      # no file: the device is served without links
        out["removed"] = server.search_register("0x77")
        print(json.dumps(out))
    """)
    found = _results(run)
    assert "Specification (USB_PD_R3.3_V1.0" in found["before"]
    assert found["broken"] == found["before"]
    assert "still serving the links loaded earlier" in run.stderr
    assert "Specification (" not in found["removed"]


def test_manifest_change_asks_for_a_restart(tmp_path):
    manifest = _copy(SPEC_FIXTURE, tmp_path / "spec")
    run = _run(manifest, """
        path = Path(os.environ["DEVICE_CONFIG"])
        out = {"before": server.list_registers()}
        def rename(m):
            m["device_name"] = "Renamed Spec"
            m["tables"] = ["2.9"]
        edit(path, rename)
        out["after"] = server.list_registers()
        print(json.dumps(out))
    """)
    found = _results(run)
    assert "changed device_name; restart the server to apply it" in run.stderr
    assert "tables" not in run.stderr.split("changed", 1)[1].split(";", 1)[0]
    assert found["after"] == found["before"]


def test_device_watches_cautions_and_dictionaries(tmp_path):
    manifest = _copy(TPS25751, tmp_path / "tps")
    run = _run(manifest, """
        print(json.dumps([str(p) for p in server.watched_paths()]))
    """)
    watched = _results(run)
    assert str(manifest.parent / "cautions.json") in watched
    assert str(manifest.parent / "tool_xml_dictionaries.json") in watched


def test_cautions_are_reloaded_when_the_file_changes(tmp_path):
    manifest = _copy(TPS25751, tmp_path / "tps")
    run = _run(manifest, """
        path = server._MANIFEST_DIR / "cautions.json"
        good = path.read_text()
        out = {"before": server.get_register("Global System Configuration")}
        def reword(notes):
            for n in notes:
                if n["name"] == "I2C Timeout":
                    n["risk"] = "Reloaded caution text."
        edit(path, reword)
        out["after"] = server.get_register("Global System Configuration")
        write(path, "[")  # unreadable: the earlier notes stay
        out["broken"] = server.get_register("Global System Configuration")
        path.unlink()      # no file: served without notes
        out["removed"] = server.get_register("Global System Configuration")
        print(json.dumps(out))
    """)
    found = _results(run)
    assert "Reloaded caution text." not in found["before"]
    assert "Reloaded caution text." in found["after"]
    assert found["broken"] == found["after"]
    assert "still serving the cautions loaded earlier" in run.stderr
    assert "Caution note" not in found["removed"]
    assert "7 fields hidden by TI's tool" in found["removed"]


def test_dictionaries_change_triggers_a_reload(tmp_path):
    manifest = _copy(TPS25751, tmp_path / "tps")
    run = _run(manifest, """
        path = server._MANIFEST_DIR / "tool_xml_dictionaries.json"
        server.get_register("MODE")
        write(path, path.read_text())  # same text, newer modification time
        server.get_register("MODE")
        print(json.dumps({}))
    """)
    _results(run)
    assert "Reloaded 45 registers" in run.stderr
