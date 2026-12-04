import os
import shutil
import subprocess
import sys
from pathlib import Path
from sysconfig import get_platform

from setuptools import Extension, setup
from setuptools.command.bdist_wheel import bdist_wheel
from setuptools.command.build_ext import build_ext
from setuptools.command.build_py import build_py


class BuildNative(build_ext):
    def get_ext_filename(self, fullname):
        filename = "omnilink_c.dll" if os.name == "nt" else "libomnilink_c.so"
        return os.path.join(*fullname.split(".")[:-1], filename)

    def build_extension(self, ext):
        source = Path(__file__).resolve().parent / "native"
        build = Path(self.build_temp).resolve() / "omnilink"
        target = Path(self.get_ext_fullpath(ext.name)).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        command = [
            "cmake", "-S", str(source), "-B", str(build),
            f"-DPython3_EXECUTABLE={sys.executable}", "-DCMAKE_BUILD_TYPE=Release",
        ]
        generator = os.getenv("CMAKE_GENERATOR", "Visual Studio")
        if os.name == "nt" and generator.startswith("Visual Studio") and not os.getenv("CMAKE_GENERATOR_PLATFORM"):
            architecture = {"win32": "Win32", "win-amd64": "x64", "win-arm64": "ARM64"}[get_platform()]
            command += ["-A", architecture]
        subprocess.run(command, check=True)
        subprocess.run(["cmake", "--build", str(build), "--config", "Release"], check=True)
        library = build / target.name
        if not library.is_file():
            library = build / "Release" / target.name
        shutil.copyfile(library, target)


class PlatformWheel(bdist_wheel):
    def get_tag(self):
        python, abi, platform = super().get_tag()
        return ("py3", "none", platform) if self.distribution.has_ext_modules() else (python, abi, platform)


class BuildWorkbench(build_py):
    def run(self):
        super().run()
        if self.editable_mode:
            return

        web = Path(__file__).resolve().parent / "web"
        output = Path(self.build_lib).resolve() / "omnilink" / "service" / "workbench"
        npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
        if npm is None:
            raise RuntimeError("Building the SDK from source requires Node.js 20.19+ and npm.")

        subprocess.run([npm, "ci", "--include=dev"], cwd=web, check=True)
        subprocess.run(
            [npm, "run", "build", "--", "--outDir", str(output), "--emptyOutDir"],
            cwd=web,
            check=True,
        )


native = [Extension("omnilink.omnilink_c", sources=[])] if sys.platform in ("win32", "linux") else []
setup(ext_modules=native, cmdclass={"build_py": BuildWorkbench, "build_ext": BuildNative,
                                   "bdist_wheel": PlatformWheel})
