/* Compute the five normal-equation sums directly in registers, preserving
 * the original 8-way NumPy pairwise order for short contiguous rows.
 * Start with eight terms, accumulate each column independently, combine
 * adjacent pairs, then add remaining terms one at a time. */

static DG_AVX2_INLINE double dg_sum8(__m256d left, __m256d right)
{
    __m128d a = _mm256_castpd256_pd128(left), b = _mm256_extractf128_pd(left, 1);
    __m128d c = _mm256_castpd256_pd128(right), d = _mm256_extractf128_pd(right, 1);
    __m128d ab = _mm_add_pd(_mm_unpacklo_pd(a, b), _mm_unpackhi_pd(a, b));
    __m128d cd = _mm_add_pd(_mm_unpacklo_pd(c, d), _mm_unpackhi_pd(c, d));
    __m128d halves = _mm_add_pd(_mm_unpacklo_pd(ab, cd), _mm_unpackhi_pd(ab, cd));
    return _mm_cvtsd_f64(_mm_add_sd(halves, _mm_unpackhi_pd(halves, halves)));
}

/* Keep the multiplication order in _ridge_fit_impl.h, including w * (f * f). */
static DG_AVX2_INLINE void dg_normal_sums(const double *factor, const double *time, const double *ridge,
                                          const double *weights, Py_ssize_t n, double *out)
{
    __m256d a0, r0, b0, d0, s0, a1, r1, b1, d1, s1;
#define OP_SET(a, b) ((a) = (b))
#define OP_ADD(a, b) ((a) = _mm256_add_pd((a), (b)))
#define GROUP4(op, offset, a, r, b, d, s)                                                              \
    do {                                                                                               \
        __m256d f = _mm256_loadu_pd(factor + (offset)), w = _mm256_loadu_pd(weights + (offset));       \
        __m256d u = _mm256_loadu_pd(time + (offset)), y = _mm256_loadu_pd(ridge + (offset));           \
        __m256d wf = _mm256_mul_pd(w, f), wf2 = _mm256_mul_pd(w, _mm256_mul_pd(f, f));                 \
        op(a, wf2);                                                                                    \
        op(r, _mm256_mul_pd(wf, y));                                                                   \
        op(b, _mm256_mul_pd(wf2, u));                                                                  \
        op(d, _mm256_mul_pd(wf2, _mm256_mul_pd(u, u)));                                                \
        op(s, _mm256_mul_pd(_mm256_mul_pd(wf, u), y));                                                 \
    } while (0)
    GROUP4(OP_SET, 0, a0, r0, b0, d0, s0);
    GROUP4(OP_SET, 4, a1, r1, b1, d1, s1);
    Py_ssize_t j = 8;
    for (; j + 8 <= n; j += 8) {
        GROUP4(OP_ADD, j, a0, r0, b0, d0, s0);
        GROUP4(OP_ADD, j + 4, a1, r1, b1, d1, s1);
    }
#undef GROUP4
#undef OP_ADD
#undef OP_SET
    double a = dg_sum8(a0, a1), r = dg_sum8(r0, r1), b = dg_sum8(b0, b1);
    double d = dg_sum8(d0, d1), s = dg_sum8(s0, s1);
    for (; j < n; ++j) {
        double f = factor[j], w = weights[j], u = time[j], y = ridge[j];
        double wf = w * f, wf2 = w * (f * f);
        a += wf2;
        r += wf * y;
        b += wf2 * u;
        d += wf2 * (u * u);
        s += (wf * u) * y;
    }
    out[0] = 0.0 + a;
    out[1] = 0.0 + r;
    out[2] = 0.0 + b;
    out[3] = 0.0 + d;
    out[4] = 0.0 + s;
}
