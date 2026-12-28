import os

from setuptools import Extension, setup


extension = Extension(
    "dopplergeist._native_ridge",
    ["src/dopplergeist/_native_ridge.c"],
    depends=["src/dopplergeist/_ridge_fit_impl.h", "src/dopplergeist/_ridge_sums.h",
             "src/dopplergeist/_native_simd.h"],
    optional=True,
    extra_compile_args=["/O2", "/fp:strict"] if os.name == "nt" else
        ["-O3", "-ffp-contract=off", "-fno-fast-math"],
    libraries=[] if os.name == "nt" else ["m"],
)

acoustic_extension = Extension(
    "dopplergeist._native_acoustic",
    ["src/dopplergeist/_native_acoustic.c"],
    depends=["src/dopplergeist/_cpu_solver.h", "src/dopplergeist/_native_simd.h"],
    optional=True,
    extra_compile_args=["/O2", "/fp:strict"] if os.name == "nt" else
        ["-O3", "-ffp-contract=off", "-fno-fast-math"],
    libraries=[] if os.name == "nt" else ["m"],
)

cpa_extension = Extension(
    "dopplergeist._native_cpa",
    ["src/dopplergeist/_native_cpa.c"],
    optional=True,
    extra_compile_args=["/O2", "/fp:strict"] if os.name == "nt" else
        ["-O3", "-ffp-contract=off", "-fno-fast-math"],
    libraries=[] if os.name == "nt" else ["m"],
)

index_extension = Extension(
    "dopplergeist._native_index",
    ["src/dopplergeist/_native_index.c"],
    optional=True,
    extra_compile_args=["/O2"] if os.name == "nt" else ["-O3"],
)

screen_extension = Extension(
    "dopplergeist._native_screen",
    ["src/dopplergeist/_native_screen.c"],
    depends=["src/dopplergeist/_screen_avx.h", "src/dopplergeist/_native_simd.h"],
    optional=True,
    extra_compile_args=["/O2", "/fp:strict"] if os.name == "nt" else
        ["-O3", "-ffp-contract=off", "-fno-fast-math"],
    libraries=[] if os.name == "nt" else ["m"],
)

trials_extension = Extension(
    "dopplergeist._native_trials",
    ["src/dopplergeist/_native_trials.c"],
    depends=["src/dopplergeist/_native_simd.h"],
    optional=True,
    extra_compile_args=["/O2", "/fp:strict"] if os.name == "nt" else
        ["-O3", "-ffp-contract=off", "-fno-fast-math"],
    libraries=[] if os.name == "nt" else ["m"],
)

inputs_extension = Extension(
    "dopplergeist._native_inputs",
    ["src/dopplergeist/_native_inputs.c"],
    optional=True,
    extra_compile_args=["/O2"] if os.name == "nt" else ["-O3"],
)

setup(ext_modules=[extension, acoustic_extension, cpa_extension, index_extension, screen_extension,
                   trials_extension, inputs_extension])
