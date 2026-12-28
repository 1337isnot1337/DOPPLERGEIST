/* Exact binary64 accelerators for the canonical acoustic solver.
 * Included by _native_acoustic.c after the original C implementation.
 * Keep the original solver on other architectures and for small epochs,
 * where global convergence can occur while individual lanes still move.
 */
#include <float.h>

#include "_native_simd.h"

#if DG_HAVE_SSE2 && (defined(__x86_64__) || defined(_M_X64)) && FLT_RADIX == 2 && \
        DBL_MANT_DIG == 53 && DBL_MAX_EXP == 1024
#define DG_ACOUSTIC_X64 1
#else
#define DG_ACOUSTIC_X64 0
#endif

static int cpu_has_avx2(void) {
#if DG_ACOUSTIC_X64 && DG_HAVE_AVX2_TARGET
    return DG_AVX2_AVAILABLE() != 0;
#else
    return 0;
#endif
}

#if DG_ACOUSTIC_X64
#if defined(_MSC_VER)
#define DG_INLINE __forceinline
#else
#define DG_INLINE inline __attribute__((always_inline))
#endif

typedef struct {
    uint16_t index[4096];
    double scale;
    size_t size;
} CpuBuckets;

/* Fast, conservative interval prediction. Never trust a prediction before
 * checking its exact half-open knot bounds, even at the last knot. */
static void cpu_buckets(const double *x, size_t m, CpuBuckets *bins) {
    bins->size = m < 512 ? m * 8 : 4096;
    double span = x[m] - x[0];
    if (span < DBL_MIN * (double)bins->size || !dg_finite(span)) {
        bins->size = 0;
        return;
    }
    bins->scale = (double)bins->size / span;
    if (!dg_finite(bins->scale) || bins->scale <= 0.0) {
        bins->size = 0;
        return;
    }
    size_t hint = 0;
    for (size_t i = 0; i < bins->size; ++i) {
        double r = x[0] + ((double)i + 0.5) / bins->scale;
        while (hint + 1 < m && r >= x[hint + 1])
            ++hint;
        bins->index[i] = (uint16_t)hint;
    }
}

static DG_INLINE size_t cpu_interval(const double *x, size_t m, double r, size_t hint,
                                     const CpuBuckets *bins) {
    if (!(r >= x[0] && r <= x[m])) return m;
    if (r >= x[hint] && r < x[hint + 1]) return hint;
    if (r == x[m]) return m - 1;
    if (bins && bins->size) {
        double key = (r - x[0]) * bins->scale;
        if (key >= 0.0 && key < bins->size) {
            size_t i = bins->index[(size_t)key];
            if (r >= x[i] && r < x[i + 1]) return i;
        }
    }
    return interval_at(x, m, r);
}

/* Adjacent components are independent. Add increasing powers as in PPoly,
 * starting at +0, with a separate rounding after every operation. */
static DG_INLINE __m128d cpu_pair(const double *base, size_t d, __m128d s, __m128d s2, __m128d s3) {
    __m128d value = _mm_add_pd(_mm_setzero_pd(), _mm_loadu_pd(base + 3 * d));
    value = _mm_add_pd(value, _mm_mul_pd(_mm_loadu_pd(base + 2 * d), s));
    value = _mm_add_pd(value, _mm_mul_pd(_mm_loadu_pd(base + d), s2));
    return _mm_add_pd(value, _mm_mul_pd(_mm_loadu_pd(base), s3));
}

static DG_INLINE double cpu_norm(__m128d xy, double z) {
    __m128d sq = _mm_mul_pd(xy, xy);
    __m128d total = _mm_add_sd(_mm_add_sd(sq, _mm_unpackhi_pd(sq, sq)), _mm_set_sd(z * z));
    return _mm_cvtsd_f64(_mm_sqrt_sd(total, total));
}

static DG_INLINE double cpu_initial(const double *p, size_t m, double s, const double *observer) {
    const size_t d = 3 * m;
    const double s2 = s * s, s3 = s2 * s;
    __m128d xy = cpu_pair(p, d, _mm_set1_pd(s), _mm_set1_pd(s2), _mm_set1_pd(s3));
    double z = (((0.0 + p[3 * d + 2]) + p[2 * d + 2] * s) + p[d + 2] * s2) + p[2] * s3;
    return cpu_norm(_mm_sub_pd(xy, _mm_loadu_pd(observer)), z - observer[2]);
}

static DG_INLINE void cpu_kinematics(const double *p, size_t m, double s, const double *observer,
                                     double *distance, double *radial) {
    const size_t d = 6 * m;
    __m128d a = _mm_set1_pd(s), b = _mm_mul_pd(a, a), c = _mm_mul_pd(b, a);
    __m128d xy = _mm_sub_pd(cpu_pair(p, d, a, b, c), _mm_loadu_pd(observer));
    __m128d zvx = cpu_pair(p + 2, d, a, b, c);
    __m128d vyz = cpu_pair(p + 4, d, a, b, c);
    double z = _mm_cvtsd_f64(zvx) - observer[2];
    *distance = cpu_norm(xy, z);
    __m128d vxy = _mm_shuffle_pd(zvx, vyz, 1);
    __m128d prod = _mm_mul_pd(xy, vxy);
    double dot = ((0.0 + _mm_cvtsd_f64(prod)) + _mm_cvtsd_f64(_mm_unpackhi_pd(prod, prod))) +
                 z * _mm_cvtsd_f64(_mm_unpackhi_pd(vyz, vyz));
    *radial = dot / *distance;
}

static int cpu_scalar(const double *t, size_t n, const double *observer, const double *p,
                      const double *x, size_t m, const double *packed, const double *packed_x,
                      size_t packed_m, double origin, double start, double end, double c,
                      double arrival_start, double arrival_end, double *factor, double *tau,
                      double *distance, uint16_t *unused) {
    (void)unused;
    size_t initial = 0;
    CpuBuckets bins;
    const CpuBuckets *map = NULL;
    if (n >= 256 && m == packed_m && !memcmp(x, packed_x, (m + 1) * sizeof(double))) {
        cpu_buckets(x, m, &bins);
        map = &bins;
    }
    /* Within each bounded block, run independent time samples before the
     * next Newton iteration. This keeps the working set local while allowing
     * independent square roots and divisions to overlap. */
    enum { width = 64 };
    for (size_t base = 0; base < n; base += width) {
        size_t hints[width];
        double residuals[width];
        size_t limit = base + width < n ? base + width : n;
        for (size_t i = base; i < limit; ++i) {
            const double received = t[i];
            if (!dg_finite(received)) return 1;
            double r = clip(received, start, end) - origin;
            initial = cpu_interval(x, m, r, initial, map);
            if (initial == m) return 1;
            double delay = cpu_initial(p + 3 * initial, m, r - x[initial], observer) / c;
            double estimate = received - delay;
            if (!dg_finite(estimate)) return 1;
            tau[i] = clip(estimate, start, end);
            hints[i - base] = initial < packed_m ? initial : 0;
        }
        for (int k = 0; k <= 10; ++k) {
            int changed = 0;
            for (size_t i = base; i < limit; ++i) {
                size_t key = i - base;
                if (hints[key] == packed_m) continue;
                double emitted = tau[i], r = emitted - origin;
                size_t interval = cpu_interval(packed_x, packed_m, r, hints[key], map);
                if (interval == packed_m) return 1;
                double dist, radial;
                cpu_kinematics(packed + 6 * interval, packed_m, r - packed_x[interval], observer, &dist,
                               &radial);
                double derivative = 1.0 + radial / c;
                if (!(dist > 0.0 && dist <= DBL_MAX && derivative > 0.0 && derivative <= DBL_MAX))
                    return 1;
                double correction = ((emitted - t[i]) + dist / c) / derivative;
                if (!dg_finite(correction)) return 1;
                residuals[key] = correction;
                distance[i] = dist;
                factor[i] = radial;
                if (k == 10) continue; /* final residual, no eleventh update */
                double estimate = emitted - correction;
                if (!dg_finite(estimate)) return 1;
                double updated = clip(estimate, start, end);
                /* At and above 2^30 s the forward ULP is at least 2^-22 s.
                 * A correction below 1e-7 s must round back to the same value
                 * (at 2^30 exactly a downward crossing is clipped). A fixed
                 * lane therefore stays fixed at the global termination point. */
                changed |= updated != emitted;
                hints[key] = updated == emitted ? packed_m : interval;
                tau[i] = updated;
            }
            if (!changed) break;
        }
        for (size_t i = base; i < limit; ++i) {
            double received = t[i], denominator = c + factor[i];
            if (!dg_finite(denominator)) return 1;
            double f = c / denominator;
            if (!dg_finite(f)) return 1;
            /* Four forward spacings equal 2^-20 throughout [2^30, 2^31). */
            double tolerance =
                    (received >= 1073741824.0 && received < 2147483648.0)
                            ? 0.00000095367431640625
                            : fmax(1e-7, 4.0 * fabs(nextafter(received, copysign(INFINITY, received)) -
                                                    received));
            if (!dg_finite(tolerance)) return 1;
            if (received >= arrival_start && received <= arrival_end) {
                if (residuals[i - base] < -tolerance || residuals[i - base] > tolerance) return 1;
                factor[i] = f;
            } else {
                factor[i] = tau[i] = distance[i] = NAN;
            }
        }
    }
    return 0;
}

#undef DG_INLINE

#if DG_HAVE_AVX2_TARGET
#if defined(_MSC_VER) && !defined(__clang__)
#pragma warning(push)
/* Explicit AVX2 intrinsics are isolated behind the runtime dispatch. */
#pragma warning(disable : 4752)
#endif

typedef __m256d V4;

/* Four independent times. The common case takes one coefficient from a
 * shared spline interval. Mixed intervals always use their own coefficients. */
static DG_AVX2_INLINE V4 same(double v) { return _mm256_set1_pd(v); }
static DG_AVX2_INLINE int all4(V4 v) { return _mm256_movemask_pd(v) == 15; }
static DG_AVX2_INLINE V4 abs4(V4 x) { return _mm256_andnot_pd(same(-0.0), x); }
static DG_AVX2_INLINE int finite4(V4 v) {
    return all4(_mm256_cmp_pd(abs4(v), same(DBL_MAX), _CMP_LE_OQ));
}
static DG_AVX2_INLINE V4 clip4(V4 v, V4 lo, V4 hi) { return _mm256_max_pd(lo, _mm256_min_pd(hi, v)); }
static DG_AVX2_INLINE V4 load4(const double *a, size_t d) {
    return _mm256_set_pd(a[3 * d], a[2 * d], a[d], a[0]);
}
static DG_AVX2_INLINE void store4(double *a, size_t d, V4 v) {
    double w[4];
    _mm256_storeu_pd(w, v);
    a[0] = w[0];
    a[d] = w[1];
    a[2 * d] = w[2];
    a[3 * d] = w[3];
}

static DG_AVX2_INLINE int poly4(const double *p, const double *x, size_t m, size_t width, V4 r,
                                size_t *hint, const CpuBuckets *bins, V4 *out) {
    size_t j = cpu_interval(x, m, _mm_cvtsd_f64(_mm256_castpd256_pd128(r)), *hint, bins);
    if (j == m) return 1;
    *hint = j;
    V4 left = same(x[j]), right = same(x[j + 1]);
    V4 inside = _mm256_and_pd(_mm256_cmp_pd(r, left, _CMP_GE_OQ),
                              j + 1 == m ? _mm256_cmp_pd(r, right, _CMP_LE_OQ)
                                         : _mm256_cmp_pd(r, right, _CMP_LT_OQ));
    size_t d = m * width;
    if (all4(inside)) {
        V4 s = _mm256_sub_pd(r, left);
        V4 s2 = _mm256_mul_pd(s, s), s3 = _mm256_mul_pd(s2, s);
        const double *b = p + j * width;
        for (size_t k = 0; k < width; ++k) {
            V4 y = _mm256_add_pd(_mm256_setzero_pd(), same(b[3 * d + k]));
            y = _mm256_add_pd(y, _mm256_mul_pd(s, same(b[2 * d + k])));
            y = _mm256_add_pd(y, _mm256_mul_pd(s2, same(b[d + k])));
            out[k] = _mm256_add_pd(y, _mm256_mul_pd(s3, same(b[k])));
        }
    } else {
        double relative[4];
        _mm256_storeu_pd(relative, r);
        int idx[4];
        idx[0] = (int)j;
        for (int k = 1; k < 4; ++k) {
            size_t slot = cpu_interval(x, m, relative[k], j, bins);
            if (slot == m) return 1;
            idx[k] = (int)slot;
        }
        __m128i offsets = _mm_loadu_si128((const __m128i *)idx);
        V4 s = _mm256_sub_pd(r, _mm256_i32gather_pd(x, offsets, 8));
        offsets = _mm_mullo_epi32(offsets, _mm_set1_epi32((int)width));
        V4 s2 = _mm256_mul_pd(s, s), s3 = _mm256_mul_pd(s2, s);
        for (size_t k = 0; k < width; ++k) {
            V4 y = _mm256_add_pd(_mm256_setzero_pd(), _mm256_i32gather_pd(p + 3 * d + k, offsets, 8));
            y = _mm256_add_pd(y, _mm256_mul_pd(s, _mm256_i32gather_pd(p + 2 * d + k, offsets, 8)));
            y = _mm256_add_pd(y, _mm256_mul_pd(s2, _mm256_i32gather_pd(p + d + k, offsets, 8)));
            out[k] = _mm256_add_pd(y, _mm256_mul_pd(s3, _mm256_i32gather_pd(p + k, offsets, 8)));
        }
    }
    return 0;
}

static DG_AVX2_INLINE V4 relative4(V4 *v, const double *observer) {
    for (int k = 0; k < 3; ++k)
        v[k] = _mm256_sub_pd(v[k], same(observer[k]));
    V4 xy = _mm256_add_pd(_mm256_mul_pd(v[0], v[0]), _mm256_mul_pd(v[1], v[1]));
    return _mm256_sqrt_pd(_mm256_add_pd(xy, _mm256_mul_pd(v[2], v[2])));
}

static DG_AVX2_DISPATCH int cpu_vector(const double *t, const double *starts, size_t n, size_t stride,
                                       const double *observer, const double *p, const double *x,
                                       size_t m, const double *packed, double origin, double start,
                                       double end, double c, double arrival_start, double arrival_end,
                                       double *factor, double *tau, double *distance) {
    enum { W = 12 };
    V4 zero = _mm256_setzero_pd(), speed = same(c), lo = same(start), hi = same(end);
    CpuBuckets bins;
    cpu_buckets(x, m, &bins);
    size_t initial = 0;
    for (size_t group = 0; group < n; group += 4 * stride) {
        /* Direct grids use the original row-major outer sum. A final block
         * of one to three rows also recomputes its preceding rows. All output
         * buffers are disjoint so these identical overwrites are private. */
        if (group > n - 4 * stride) group = n - 4 * stride;
        V4 clocks = starts ? _mm256_loadu_pd(starts + group / stride) : zero;
        for (size_t first = 0; first < stride; first += W) {
            V4 ri[W], ti[W], dist[W], radial[W], residual[W];
            size_t hints[W];
            size_t count = stride - first < W ? stride - first : W;
            size_t base = group + first;
            for (size_t i = 0; i < count; ++i) {
                V4 r = starts ? _mm256_add_pd(clocks, same(t[first + i])) : load4(t + base + i, stride);
                if (!all4(_mm256_and_pd(_mm256_cmp_pd(r, same(1073741824.0), _CMP_GE_OQ),
                                        _mm256_cmp_pd(r, same(2147483648.0), _CMP_LT_OQ))))
                    return 1;
                V4 v[3];
                if (poly4(p, x, m, 3, _mm256_sub_pd(clip4(r, lo, hi), same(origin)), &initial, &bins,
                          v))
                    return 1;
                V4 t0 = _mm256_sub_pd(r, _mm256_div_pd(relative4(v, observer), speed));
                if (!finite4(t0)) return 1;
                ri[i] = r;
                ti[i] = clip4(t0, lo, hi);
                hints[i] = initial;
            }
            for (int iter = 0; iter <= 10; ++iter) {
                int changed = 0;
                for (size_t i = 0; i < count; ++i) {
                    if (hints[i] == m) continue;
                    V4 v[6], y = ti[i];
                    if (poly4(packed, x, m, 6, _mm256_sub_pd(y, same(origin)), &hints[i], &bins, v))
                        return 1;
                    V4 d = relative4(v, observer);
                    V4 dot = _mm256_add_pd(zero, _mm256_mul_pd(v[0], v[3]));
                    dot = _mm256_add_pd(dot, _mm256_mul_pd(v[1], v[4]));
                    dot = _mm256_add_pd(dot, _mm256_mul_pd(v[2], v[5]));
                    V4 u = _mm256_div_pd(dot, d);
                    V4 deriv = _mm256_add_pd(same(1.0), _mm256_div_pd(u, speed));
                    if (!all4(_mm256_and_pd(_mm256_cmp_pd(d, zero, _CMP_GT_OQ),
                                            _mm256_cmp_pd(deriv, zero, _CMP_GT_OQ))) ||
                        !finite4(d) || !finite4(deriv))
                        return 1;
                    V4 correction = _mm256_div_pd(
                            _mm256_add_pd(_mm256_sub_pd(y, ri[i]), _mm256_div_pd(d, speed)), deriv);
                    if (!finite4(correction)) return 1;
                    dist[i] = d;
                    radial[i] = u;
                    residual[i] = correction;
                    if (iter == 10) continue;
                    V4 estimate = _mm256_sub_pd(y, correction);
                    if (!finite4(estimate)) return 1;
                    V4 updated = clip4(estimate, lo, hi);
                    if (all4(_mm256_cmp_pd(updated, y, _CMP_EQ_OQ)))
                        hints[i] = m;
                    else
                        changed = 1;
                    ti[i] = updated;
                }
                if (!changed) break;
            }
            for (size_t i = 0; i < count; ++i) {
                size_t k = base + i;
                V4 den = _mm256_add_pd(speed, radial[i]);
                V4 f = _mm256_div_pd(speed, den);
                if (!finite4(den) || !finite4(f)) return 1;
                V4 ok = _mm256_and_pd(_mm256_cmp_pd(ri[i], same(arrival_start), _CMP_GE_OQ),
                                      _mm256_cmp_pd(ri[i], same(arrival_end), _CMP_LE_OQ));
                V4 bad = _mm256_cmp_pd(abs4(residual[i]), same(0.00000095367431640625), _CMP_GT_OQ);
                if (_mm256_movemask_pd(_mm256_and_pd(ok, bad))) return 1;
                store4(factor + k, stride, _mm256_blendv_pd(same(NAN), f, ok));
                store4(tau + k, stride, _mm256_blendv_pd(same(NAN), ti[i], ok));
                if (distance) store4(distance + k, stride, _mm256_blendv_pd(same(NAN), dist[i], ok));
            }
        }
    }
    return 0;
}

#if defined(_MSC_VER) && !defined(__clang__)
#pragma warning(pop)
#endif
#endif /* DG_HAVE_AVX2_TARGET */

static int cpu_acoustic(const double *t, size_t n, const double *observer, const double *p,
                        const double *x, size_t m, const double *packed, const double *packed_x,
                        size_t packed_m, double origin, double start, double end, double c,
                        double arrival_start, double arrival_end, double *factor, double *tau,
                        double *distance, uint16_t *unused) {
    size_t done = 0;
#if DG_HAVE_AVX2_TARGET
    if (n >= 1024 && m == packed_m && !memcmp(x, packed_x, (m + 1) * sizeof *x) && cpu_has_avx2()) {
        /* Columns of consecutive clock trials tend to touch the same knots.
         * This is only a traversal order. No shape assumption affects results. */
        size_t stride = 1;
        while (stride < 512 && stride <= n / 4 && t[stride] >= t[stride - 1])
            ++stride;
        if (stride < 512 && stride <= n / 4) {
            done = (n / (4 * stride)) * (4 * stride);
            if (cpu_vector(t, NULL, done, stride, observer, p, x, m, packed, origin, start, end, c,
                           arrival_start, arrival_end, factor, tau, distance))
                done = 0;
        }
    }
    if (done == n) return 0;
#endif
    return cpu_scalar(t + done, n - done, observer, p, x, m, packed, packed_x, packed_m, origin, start,
                      end, c, arrival_start, arrival_end, factor + done, tau + done, distance + done,
                      unused);
}

#else
/* Use the unmodified all-lane solver for both flat and expanded grid calls. */
#define cpu_acoustic dg_acoustic
#define cpu_scalar dg_acoustic
#endif
