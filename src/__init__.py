"""RoboMaster RTT workbench."""


def get_build_hook():
    """Map the renamed package in editable wheels, which Hatch cannot auto-detect."""
    from pathlib import Path

    from hatchling.builders.hooks.plugin.interface import BuildHookInterface

    class EditablePackage(BuildHookInterface):
        def initialize(self, version, build_data):
            if version != "editable":
                return
            root = Path(self.root)
            module = root / "src" / "__init__.py"
            pth = root / "build" / "workbench_editable.pth"
            pth.parent.mkdir(exist_ok=True)
            pth.write_text(
                "import sys, importlib.util; "
                f"s = importlib.util.spec_from_file_location('rm_rtt_workbench', {str(module)!r}); "
                "m = importlib.util.module_from_spec(s); "
                "sys.modules[s.name] = m; s.loader.exec_module(m)\n",
                encoding="ascii",
                errors="backslashreplace",
            )
            build_data["force_include"][str(pth)] = pth.name

    return EditablePackage
