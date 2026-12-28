/* Optional x86 instructions for the acoustic, ridge and screen kernels.
 * Compile the whole extension for the baseline architecture. Only functions
 * reached through DG_AVX2_AVAILABLE() may contain AVX2 instructions.
 * Define DG_DISABLE_SIMD to compile just the portable implementations. */
#ifndef DG_NATIVE_SIMD_H
#define DG_NATIVE_SIMD_H

#include <math.h>
#include <stdint.h>
#include <string.h>

#if defined(_MSC_VER) && defined(_M_X64) && !defined(_M_ARM64EC)
#include <windows.h>

/* MSVC's isfinite can spill the inner loop's registers across calls to
 * _dclass. On Windows x64, a double is IEEE binary64. */
static __forceinline int
dg_finite(double value)
{
    uint64_t bits;
    memcpy(&bits, &value, sizeof(bits));
    return (bits & UINT64_C(0x7ff0000000000000)) != UINT64_C(0x7ff0000000000000);
}
#else
#define dg_finite(value) isfinite(value)
#endif

#if !defined(_M_ARM64EC) && !defined(DG_DISABLE_SIMD)
#if defined(__SSE2__) || defined(_M_X64) || (defined(_M_IX86_FP) && _M_IX86_FP >= 2)
#include <emmintrin.h>
#define DG_HAVE_SSE2 1
#endif

#if defined(_MSC_VER) && defined(_M_X64) && defined(PF_AVX2_INSTRUCTIONS_AVAILABLE)
/* The Windows feature check includes OS support for saving the YMM state.
 * Older SDKs that lack this constant keep the baseline implementation. */
#define DG_AVX2_AVAILABLE() IsProcessorFeaturePresent(PF_AVX2_INSTRUCTIONS_AVAILABLE)
#elif !defined(_MSC_VER) && (defined(__x86_64__) || defined(__i386__)) && \
      (defined(__GNUC__) || defined(__clang__))
#define DG_AVX2_AVAILABLE() __builtin_cpu_supports("avx2")
#endif
#endif

#ifndef DG_HAVE_SSE2
#define DG_HAVE_SSE2 0
#endif
#ifdef DG_AVX2_AVAILABLE
#include <immintrin.h>
#if defined(_MSC_VER) && defined(__clang__)
/* At baseline x64, clang-cl omits these declarations from immintrin.h
 * even for functions annotated with target("avx2"). Keep the baseline
 * flags and include only the extra declarations those functions need. */
#include <smmintrin.h>
#include <avxintrin.h>
#include <avx2intrin.h>
#endif
#define DG_HAVE_AVX2_TARGET 1
#if defined(_MSC_VER) && !defined(__clang__)
#define DG_AVX2_DISPATCH __declspec(noinline)
#define DG_AVX2_INLINE __forceinline
#else
#define DG_AVX2_DISPATCH __attribute__((target("avx2"), noinline))
#define DG_AVX2_INLINE inline __attribute__((target("avx2"), always_inline))
#endif
#else
#define DG_HAVE_AVX2_TARGET 0
#endif

#endif
