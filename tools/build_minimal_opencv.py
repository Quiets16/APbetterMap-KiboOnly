"""本地编译最小化 OpenCV Python 扩展（仅 core + imgproc + imgcodecs + JPEG/PNG/WEBP）并打包为可复用 .whl。

默认输出到仓库外目录 D:\\APbetterMap\\wheels\\，不进入 Git；
日常开发仍兼容 PyPI 官方 opencv-python-headless，打包轻量化发行版时安装本脚本产出的 .whl 即可。
"""
import argparse
import base64
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
import tarfile
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bsm import net

OPENCV_VERSION = "4.11.0"
OPENCV_SDIST_VERSION = "4.11.0.86"
OPENCV_SDIST_URLS = (
    "https://pypi.tuna.tsinghua.edu.cn/packages/36/2f/5b2b3ba52c864848885ba988f24b7f105052f68da9ab0e693cc7c25b0b30/"
    f"opencv-python-headless-{OPENCV_SDIST_VERSION}.tar.gz",
    "https://files.pythonhosted.org/packages/36/2f/5b2b3ba52c864848885ba988f24b7f105052f68da9ab0e693cc7c25b0b30/"
    f"opencv-python-headless-{OPENCV_SDIST_VERSION}.tar.gz",
)
OPENCV_SDIST_SHA256 = "996eb282ca4b43ec6a3972414de0e2331f5d9cda2b41091a49739c19fb843798"
OPENCV_ZIP_URL = f"https://github.com/opencv/opencv/archive/refs/tags/{OPENCV_VERSION}.zip"

REQUIRED_CV2_SYMBOLS = (
    "cvtColor", "resize", "GaussianBlur", "Sobel", "magnitude", "subtract",
    "connectedComponentsWithStats", "remap", "warpAffine", "matchTemplate",
    "erode", "dilate", "morphologyEx", "getStructuringElement", "HoughCircles",
    "imdecode", "imencode", "split", "max", "min", "blur", "minMaxLoc",
    "countNonZero", "setNumThreads", "copyMakeBorder", "Canny", "inRange",
    "normalize", "threshold", "createCLAHE", "boundingRect", "circle",
    "polylines", "fillConvexPoly", "getTextSize", "putText", "line",
    "getRotationMatrix2D", "LUT", "copyTo", "integral", "MORPH_TOPHAT", "error",
    "IMWRITE_JPEG_QUALITY", "IMWRITE_PNG_COMPRESSION", "IMWRITE_WEBP_QUALITY",
    "IMREAD_COLOR", "IMREAD_UNCHANGED", "TM_CCOEFF_NORMED", "TM_CCORR",
)


def _find_python_dll():
    base = Path(sysconfig.get_config_var("installed_base") or sys.base_prefix)
    ver = f"{sys.version_info.major}{sys.version_info.minor}"
    for cand in (
        base / f"python{ver}.dll",
        Path(sys.executable).resolve().parent / f"python{ver}.dll",
    ):
        if cand.is_file():
            return cand
    raise FileNotFoundError(f"未找到 python{ver}.dll（检索目录：{base}）")


def _find_python_lib():
    base = Path(sysconfig.get_config_var("installed_base") or sys.base_prefix)
    ver = f"{sys.version_info.major}{sys.version_info.minor}"
    cand = base / "libs" / f"python{ver}.lib"
    if cand.is_file():
        return cand
    return _find_python_dll()


def _detect_msvc_vcvars():
    vswhere = Path(r"C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe")
    if not vswhere.is_file():
        return None
    try:
        out = subprocess.check_output(
            [str(vswhere), "-latest", "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
             "-property", "installationPath"],
            text=True,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return None
    if not out:
        return None
    vcvars = Path(out) / "VC" / "Auxiliary" / "Build" / "vcvars64.bat"
    return vcvars if vcvars.is_file() else None


def _extract_sdist_opencv(tgz_path: Path, src_dir: Path, sdist_version: str) -> Path:
    prefix = f"opencv-python-headless-{sdist_version}/opencv/"
    if src_dir.exists():
        shutil.rmtree(src_dir)
    with tarfile.open(tgz_path, "r:gz") as tf:
        members = []
        for member in tf.getmembers():
            if member.name.startswith(prefix) and len(member.name) > len(prefix):
                member.name = member.name[len(prefix):]
                members.append(member)
        tf.extractall(src_dir, members=members, filter="data")
    if not (src_dir / "CMakeLists.txt").is_file():
        raise RuntimeError(f"解压 sdist 后未找到 {src_dir / 'CMakeLists.txt'}")
    return src_dir


def _ensure_source(src_cache_dir: Path, version: str) -> Path:
    src_cache_dir.mkdir(parents=True, exist_ok=True)
    src_dir = src_cache_dir / f"opencv-{version}"
    if src_dir.is_dir() and (src_dir / "CMakeLists.txt").is_file():
        return src_dir
    if version == OPENCV_VERSION:
        tgz_path = src_cache_dir / f"opencv-python-headless-{OPENCV_SDIST_VERSION}.tar.gz"
        if not tgz_path.is_file():
            for url in OPENCV_SDIST_URLS:
                try:
                    print(f"正在下载 OpenCV {version} 源码包：{url}", flush=True)
                    part = tgz_path.with_suffix(".gz.part")
                    net.http_download_file(url, part, timeout=30.0)
                    digest = hashlib.sha256(part.read_bytes()).hexdigest()
                    if digest != OPENCV_SDIST_SHA256:
                        part.unlink(missing_ok=True)
                        raise RuntimeError(f"源码包 SHA-256 校验失败: {digest}")
                    part.replace(tgz_path)
                    break
                except Exception as exc:  # noqa: BLE001
                    print(f"下载失败，尝试下一个源：{exc}", flush=True)
        if tgz_path.is_file():
            print(f"正在解压 sdist 源码到 {src_dir}…", flush=True)
            return _extract_sdist_opencv(tgz_path, src_dir, OPENCV_SDIST_VERSION)
    zip_path = src_cache_dir / f"opencv-{version}.zip"
    if not zip_path.is_file():
        url = f"https://github.com/opencv/opencv/archive/refs/tags/{version}.zip"
        print(f"正在下载 OpenCV {version} 源码：{url}", flush=True)
        part = zip_path.with_suffix(".zip.part")
        net.http_download_file(url, part, timeout=60.0)
        part.replace(zip_path)
    print(f"正在解压源码到 {src_dir}…", flush=True)
    with ZipFile(zip_path, "r") as zf:
        zf.extractall(src_cache_dir)
    if not (src_dir / "CMakeLists.txt").is_file():
        raise RuntimeError(f"解压后未找到 {src_dir / 'CMakeLists.txt'}")
    return src_dir


def _build_wheel(pyd_path: Path, version: str, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    py_tag = f"cp{sys.version_info.major}{sys.version_info.minor}"
    dist_name = "opencv_python_headless"
    whl_version = f"{version}+minimal"
    dist_info = f"{dist_name}-{whl_version}.dist-info"
    whl_path = out_dir / f"{dist_name}-{whl_version}-{py_tag}-{py_tag}-win_amd64.whl"

    metadata = (
        "Metadata-Version: 2.1\n"
        f"Name: opencv-python-headless\n"
        f"Version: {whl_version}\n"
        "Summary: Minimal headless OpenCV (core+imgproc+imgcodecs) for APbetterMap-KiboOnly\n"
        "Requires-Dist: numpy>=2.0\n"
    ).encode("utf-8")

    wheel_meta = (
        "Wheel-Version: 1.0\n"
        "Generator: build_minimal_opencv.py\n"
        "Root-Is-Purelib: false\n"
        f"Tag: {py_tag}-{py_tag}-win_amd64\n"
    ).encode("utf-8")

    ext_name = f"cv2.{py_tag}-win_amd64.pyd"
    entries = [
        (ext_name, pyd_path.read_bytes()),
        (f"{dist_info}/METADATA", metadata),
        (f"{dist_info}/WHEEL", wheel_meta),
        (f"{dist_info}/top_level.txt", b"cv2\n"),
    ]
    record_lines = []
    with ZipFile(whl_path, "w", compression=ZIP_DEFLATED, compresslevel=9) as zf:
        for arcname, data in entries:
            zf.writestr(arcname, data)
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")
            record_lines.append(f"{arcname},sha256={digest},{len(data)}")
        record_name = f"{dist_info}/RECORD"
        record_lines.append(f"{record_name},,")
        zf.writestr(record_name, ("\n".join(record_lines) + "\n").encode("utf-8"))
    return whl_path


def _verify_pyd(pyd_path: Path):
    objdump = shutil.which("objdump")
    if objdump:
        out = subprocess.check_output([objdump, "-p", str(pyd_path)], text=True, errors="replace")
        dlls = [line.split(":", 1)[1].strip() for line in out.splitlines() if "DLL Name:" in line]
        print("cv2.pyd 依赖 DLL:", dlls, flush=True)
        bad_dlls = [d for d in dlls if any(k in d.lower() for k in ("libstdc++", "libgcc", "winpthread", "mingw"))]
        if bad_dlls:
            raise RuntimeError(f"cv2.pyd 存在未静态链接的 MinGW 运行时依赖: {bad_dlls}")

    # 在隔离临时目录加载刚编译的顶层 cv2.pyd 并逐项验证全部业务 API 与 PNG/JPEG/WebP 编解码
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        shutil.copy2(pyd_path, Path(td) / pyd_path.name)
        check_code = f"""
import sys
sys.path.insert(0, {str(Path(td))!r})
import cv2, numpy as np
assert cv2.__file__.startswith({str(Path(td))!r}), cv2.__file__
missing = [name for name in {REQUIRED_CV2_SYMBOLS!r} if not hasattr(cv2, name)]
assert not missing, f"缺少符号: {{missing}}"
img = np.full((64, 64, 3), (40, 120, 200), dtype=np.uint8)
for ext, params in (
    (".png", [cv2.IMWRITE_PNG_COMPRESSION, 6]),
    (".jpg", [cv2.IMWRITE_JPEG_QUALITY, 90]),
    (".webp", [cv2.IMWRITE_WEBP_QUALITY, 85]),
):
    ok, buf = cv2.imencode(ext, img, params)
    assert ok and len(buf) > 16, ext
    dec = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    assert dec is not None and dec.shape == (64, 64, 3), ext
gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
res = cv2.matchTemplate(gray, gray[:16, :16], cv2.TM_CCOEFF_NORMED)
assert res.shape == (49, 49)
clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
assert clahe.apply(gray).shape == (64, 64)
print("VERIFY_OK version=", cv2.__version__)
"""
        subprocess.run([sys.executable, "-c", check_code], check=True)


def build_minimal_opencv(*, version=OPENCV_VERSION, out_dir: Path, work_dir: Path, jobs: int, reuse_build: bool = False):
    import numpy as np

    cmake = shutil.which("cmake")
    ninja = shutil.which("ninja")
    if not cmake or not ninja:
        raise RuntimeError(f"需要 cmake 与 ninja（当前 cmake={cmake}, ninja={ninja}）")

    src_dir = _ensure_source(work_dir / "_src", version)
    build_dir = work_dir / f"build-{version}"
    if build_dir.exists() and not reuse_build:
        shutil.rmtree(build_dir)
    build_dir.mkdir(parents=True, exist_ok=True)

    py_inc = Path(sysconfig.get_path("include"))
    np_inc = Path(np.get_include())
    vcvars = _detect_msvc_vcvars()
    use_msvc = vcvars is not None
    py_lib = _find_python_lib() if use_msvc else _find_python_dll()

    cmake_args = [
        cmake,
        "-S", src_dir.as_posix(),
        "-B", build_dir.as_posix(),
        "-G", "Ninja",
        "-DCMAKE_BUILD_TYPE=Release",
        "-DBUILD_SHARED_LIBS=OFF",
        "-DBUILD_LIST=core,imgproc,imgcodecs,python3",
        "-DBUILD_opencv_python2=OFF",
        "-DBUILD_opencv_python3=ON",
        "-DBUILD_opencv_python_bindings_generator=ON",
        "-DOPENCV_FORCE_PYTHON_LIBS=ON",
        f"-DPYTHON3_EXECUTABLE={Path(sys.executable).as_posix()}",
        f"-DPYTHON3_INCLUDE_DIR={py_inc.as_posix()}",
        f"-DPYTHON3_LIBRARY={py_lib.as_posix()}",
        f"-DPYTHON3_NUMPY_INCLUDE_DIRS={np_inc.as_posix()}",
        f"-DPYTHON3_PACKAGES_PATH={(build_dir / 'python_pkg').as_posix()}",
        "-DWITH_JPEG=ON",
        "-DBUILD_JPEG=ON",
        "-DWITH_JPEGXL=OFF",
        "-DWITH_PNG=ON",
        "-DBUILD_PNG=ON",
        "-DBUILD_ZLIB=ON",
        "-DWITH_WEBP=ON",
        "-DBUILD_WEBP=ON",
        "-DWITH_TIFF=OFF",
        "-DWITH_OPENEXR=OFF",
        "-DWITH_JASPER=OFF",
        "-DWITH_OPENJPEG=OFF",
        "-DWITH_IMGCODEC_HDR=OFF",
        "-DWITH_IMGCODEC_SUNRASTER=OFF",
        "-DWITH_IMGCODEC_PXM=OFF",
        "-DWITH_IMGCODEC_PFM=OFF",
        "-DWITH_IMGCODEC_GIF=OFF",
        "-DWITH_FFMPEG=OFF",
        "-DWITH_GSTREAMER=OFF",
        "-DWITH_MSMF=OFF",
        "-DWITH_DSHOW=OFF",
        "-DWITH_DIRECTX=OFF",
        "-DWITH_OPENCL=OFF",
        "-DWITH_OPENCLAMDBLAS=OFF",
        "-DWITH_OPENCLAMDFFT=OFF",
        "-DWITH_IPP=OFF",
        "-DWITH_ITT=OFF",
        "-DWITH_EIGEN=OFF",
        "-DWITH_LAPACK=OFF",
        "-DWITH_TBB=OFF",
        "-DWITH_OPENMP=OFF",
        "-DWITH_CUDA=OFF",
        "-DWITH_PROTOBUF=OFF",
        "-DWITH_QUIRC=OFF",
        "-DWITH_OBSENSOR=OFF",
        "-DWITH_ADE=OFF",
        "-DWITH_WIN32UI=OFF",
        "-DWITH_FLATBUFFERS=OFF",
        "-DWITH_1394=OFF",
        "-DWITH_VTK=OFF",
        "-DBUILD_TESTS=OFF",
        "-DBUILD_PERF_TESTS=OFF",
        "-DBUILD_EXAMPLES=OFF",
        "-DBUILD_DOCS=OFF",
        "-DBUILD_JAVA=OFF",
        "-DBUILD_opencv_apps=OFF",
        "-DENABLE_PRECOMPILED_HEADERS=OFF",
        "-DCV_TRACE=OFF",
        "-DOPENCV_ENABLE_ALLOCATOR_STATS=OFF",
        "-DCPU_BASELINE=SSE3",
        "-DCPU_DISPATCH=SSE4_2;AVX2",
    ]

    if use_msvc:
        print(f"检测到 MSVC 工具链：{vcvars}", flush=True)
        cmake_args += [
            "-DCMAKE_C_COMPILER=cl",
            "-DCMAKE_CXX_COMPILER=cl",
            "-DCMAKE_SHARED_LINKER_FLAGS_RELEASE=/OPT:REF /OPT:ICF",
        ]
        cfg_cmd = f'call "{vcvars}" && ' + subprocess.list2cmdline(cmake_args)
        bld_cmd = f'call "{vcvars}" && ' + subprocess.list2cmdline(
            [cmake, "--build", str(build_dir), "--target", "opencv_python3", "-j", str(jobs)]
        )
        subprocess.run(cfg_cmd, shell=True, check=True)
        subprocess.run(bld_cmd, shell=True, check=True)
    else:
        gcc = shutil.which("gcc")
        gxx = shutil.which("g++")
        if not gcc or not gxx:
            raise RuntimeError("未检测到 MSVC 也未检测到 MinGW gcc/g++")
        print(f"使用 MinGW-w64 工具链：{gxx}", flush=True)
        common_flags = "-O2 -ffunction-sections -fdata-sections"
        link_flags = (
            "-Wl,--gc-sections -s "
            "-static-libgcc -static-libstdc++ "
            "-Wl,-Bstatic,--whole-archive -lwinpthread -Wl,--no-whole-archive"
        )
        cmake_args += [
            f"-DCMAKE_C_COMPILER={Path(gcc).as_posix()}",
            f"-DCMAKE_CXX_COMPILER={Path(gxx).as_posix()}",
            "-DOPENCV_ENABLE_CXX11=ON",
            f"-DCMAKE_C_FLAGS_RELEASE={common_flags}",
            f"-DCMAKE_CXX_FLAGS_RELEASE={common_flags} -D_hypot=hypot",
            f"-DCMAKE_MODULE_LINKER_FLAGS_RELEASE={link_flags}",
            f"-DCMAKE_SHARED_LINKER_FLAGS_RELEASE={link_flags}",
            "-DWITH_PTHREADS_PF=OFF",
        ]
        subprocess.run(cmake_args, check=True)
        subprocess.run(
            [cmake, "--build", str(build_dir), "--target", "opencv_python3", "-j", str(jobs)],
            check=True,
        )

    pyds = list((build_dir / "lib").rglob("cv2*.pyd"))
    if not pyds:
        pyds = list(build_dir.rglob("cv2*.pyd"))
    if not pyds:
        raise RuntimeError(f"编译完成但未找到 cv2.pyd（目录：{build_dir}）")
    pyd_path = pyds[0]
    strip_exe = shutil.which("strip")
    if not use_msvc and strip_exe:
        subprocess.run([strip_exe, "--strip-unneeded", str(pyd_path)], check=True)
    print(f"编译成功：{pyd_path} ({pyd_path.stat().st_size / 1048576:.2f} MB)", flush=True)
    _verify_pyd(pyd_path)
    whl_path = _build_wheel(pyd_path, version, out_dir)
    print(f"Wheel 生成完成：{whl_path} ({whl_path.stat().st_size / 1048576:.2f} MB)", flush=True)
    return whl_path


def main():
    parser = argparse.ArgumentParser(description="编译最小化 OpenCV (core+imgproc+imgcodecs) wheel")
    parser.add_argument("--version", default=OPENCV_VERSION, help=f"OpenCV 版本（默认 {OPENCV_VERSION}）")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "wheels",
        help="输出 .whl 目录（默认仓库外 D:\\APbetterMap\\wheels）",
    )
    parser.add_argument(
        "--work-dir",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "wheels" / "_work",
        help="源码与编译临时目录",
    )
    parser.add_argument("-j", "--jobs", type=int, default=max(4, os.cpu_count() or 8), help="并行编译线程数")
    parser.add_argument("--reuse-build", action="store_true", help="复用已有 build 目录增量编译/重链")
    args = parser.parse_args()
    build_minimal_opencv(
        version=args.version,
        out_dir=args.out_dir,
        work_dir=args.work_dir,
        jobs=args.jobs,
        reuse_build=args.reuse_build,
    )


if __name__ == "__main__":
    main()
