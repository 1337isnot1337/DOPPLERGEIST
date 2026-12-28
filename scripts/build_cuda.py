"""Build the two optional PTX kernels in a source checkout before pip install."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def compiler_options():
    if os.name != "nt" or shutil.which("cl"):
        return []
    locator = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft Visual Studio/Installer/vswhere.exe"
    matches = subprocess.check_output([
        locator, "-all", "-products", "*", "-requires",
        "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-find",
        r"VC\Tools\MSVC\**\bin\Hostx64\x64\cl.exe",
    ], text=True).splitlines()
    if not matches:
        raise RuntimeError("Missing Visual C++ build tools")
    return ["--compiler-bindir", str(Path(matches[-1]).parent)]


def main():
    root = Path(__file__).resolve().parents[1] / "src/dopplergeist"
    options = ["--ptx", "-arch=compute_75", "-O3", "--fmad=false", *compiler_options()]
    kernels = (("acoustic.cu", "acoustic.ptx"), ("median.cu", "gpu_median.ptx"))
    with tempfile.TemporaryDirectory(dir=root) as folder:
        for source, target in kernels:
            subprocess.run(["nvcc", *options, source, "-o", Path(folder) / target],
                           cwd=root, check=True)
        for _, target in kernels:
            (Path(folder) / target).replace(root / target)


if __name__ == "__main__":
    main()
