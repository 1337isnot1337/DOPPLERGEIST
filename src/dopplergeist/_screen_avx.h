/* Simultaneously evaluate four active rows. Each SIMD lane is one row.
 * Multiple active rows use serial sums over the exact selected order.
 * Singletons retain the original NumPy pairwise reduction in bound_row.
 * On failure retry this group and all remaining rows with bound_row. */
#ifdef _MSC_VER
#pragma warning(push)
#pragma warning(disable : 4752) /* AVX2 guarded by the runtime check in loss_lower_bounds. */
#endif

static DG_AVX2_DISPATCH void dg_hypots(double sigma, double *r, Py_ssize_t total)
{
    for (Py_ssize_t j = 0; j < total; ++j)
        r[j] = r[j] / hypot(sigma, r[j]);
}

#define DG4ADD _mm256_add_pd
#define DG4SUB _mm256_sub_pd
#define DG4MUL _mm256_mul_pd
#define DG4DIV _mm256_div_pd
#define DG4SET _mm256_set1_pd
#define DG4ABS(x) _mm256_andnot_pd(_mm256_set1_pd(-0.0), (x))
#define DG4FIN(x) (_mm256_movemask_pd(_mm256_cmp_pd(DG4ABS(x), DG4SET(DBL_MAX), _CMP_LE_OQ)) == 15)

static DG_AVX2_DISPATCH int dg_bound4(const double *factors, const double *emissions, Py_ssize_t all,
                                      const Py_ssize_t *active, const double *ridge,
                                      const double *weight, const Py_ssize_t *selected, Py_ssize_t n,
                                      double sigma, double fraction, double high, double weight_sum,
                                      double *lower)
{
    typedef __m256d V;
    V zero = _mm256_setzero_pd();
    double span4[4], ref4[4];
    for (int k = 0; k < 4; ++k) {
        const double *e = emissions + active[k] * all;
        double lo = e[0], hi = e[0];
        for (Py_ssize_t j = 1; j < all; ++j) {
            if (e[j] < lo) lo = e[j];
            if (e[j] > hi) hi = e[j];
        }
        span4[k] = hi - lo;
        ref4[k] = (lo + hi) / 2.0;
        if (!(span4[k] > 1e-5) || !dg_finite(span4[k]) || !dg_finite(ref4[k])) return 0;
    }
    const __m256i offsets =
        _mm256_set_epi64x(active[3] * all, active[2] * all, active[1] * all, active[0] * all);
    const V span = _mm256_loadu_pd(span4), ref = _mm256_loadu_pd(ref4);
    V x[SCREEN_SAMPLES], z[SCREEN_SAMPLES], dual[SCREEN_SAMPLES];
    double r[4 * SCREEN_SAMPLES];
    V a = zero, b = zero, d = zero, p = zero, q = zero;
    for (Py_ssize_t j = 0; j < n; ++j) {
        Py_ssize_t k = selected[j];
        V w = DG4SET(weight[k]), y = DG4SET(ridge[k]);
        x[j] = _mm256_i64gather_pd(factors + k, offsets, 8);
        V e = _mm256_i64gather_pd(emissions + k, offsets, 8);
        z[j] = DG4MUL(x[j], DG4DIV(DG4SUB(e, ref), span));
        V wx = DG4MUL(w, x[j]), wz = DG4MUL(w, z[j]);
        a = DG4ADD(a, DG4MUL(wx, x[j]));
        b = DG4ADD(b, DG4MUL(wx, z[j]));
        d = DG4ADD(d, DG4MUL(wz, z[j]));
        p = DG4ADD(p, DG4MUL(wx, y));
        q = DG4ADD(q, DG4MUL(wz, y));
    }
    V det = DG4SUB(DG4MUL(a, d), DG4MUL(b, b));
    if (!DG4FIN(a) || !DG4FIN(b) || !DG4FIN(d) || !DG4FIN(p) || !DG4FIN(q) || !DG4FIN(det) ||
        _mm256_movemask_pd(_mm256_cmp_pd(det, DG4MUL(DG4MUL(DG4SET(1e-10), a), d), _CMP_GT_OQ)) != 15)
        return 0;
    V alpha = DG4DIV(DG4SUB(DG4MUL(d, p), DG4MUL(b, q)), det);
    V beta = DG4DIV(DG4SUB(DG4MUL(a, q), DG4MUL(b, p)), det);
    double two_sigma = 2.0 * sigma;
    if (!DG4FIN(alpha) || !DG4FIN(beta) || !dg_finite(two_sigma)) return 0;
    for (Py_ssize_t j = 0; j < n; ++j) {
        V y = DG4SET(ridge[selected[j]]);
        V residual = DG4SUB(DG4SUB(y, DG4MUL(alpha, x[j])), DG4MUL(beta, z[j]));
        _mm256_storeu_pd(r + 4 * j, residual);
    }
    /* Use the same scalar hypot as bound_row for each sample. */
    dg_hypots(sigma, r, 4 * n);
    p = q = zero;
    for (Py_ssize_t j = 0; j < n; ++j) {
        V sw = DG4SET(two_sigma * weight[selected[j]]);
        dual[j] = DG4MUL(sw, _mm256_loadu_pd(r + 4 * j));
        p = DG4ADD(p, DG4MUL(x[j], dual[j]));
        q = DG4ADD(q, DG4MUL(z[j], dual[j]));
    }
    alpha = DG4DIV(DG4SUB(DG4MUL(d, p), DG4MUL(b, q)), det);
    beta = DG4DIV(DG4SUB(DG4MUL(a, q), DG4MUL(b, p)), det);
    if (!DG4FIN(alpha) || !DG4FIN(beta)) return 0;
    V max_fraction = zero;
    for (Py_ssize_t j = 0; j < n; ++j) {
        const double w = weight[selected[j]];
        V error = DG4ADD(DG4MUL(alpha, x[j]), DG4MUL(beta, z[j]));
        V f = DG4DIV(DG4SUB(dual[j], DG4MUL(DG4SET(w), error)), DG4SET(two_sigma * w));
        if (!DG4FIN(f)) return 0;
        dual[j] = f;
        max_fraction = _mm256_max_pd(max_fraction, DG4ABS(f));
    }
    const V one = DG4SET(1.0);
    V scale = _mm256_max_pd(one, DG4DIV(max_fraction, DG4SET(1.0 - 1e-10)));
    if (!DG4FIN(scale)) return 0;
    V xx = zero, zz = zero, dy = zero, cc = zero, absdy = zero;
    for (Py_ssize_t j = 0; j < n; ++j) {
        Py_ssize_t k = selected[j];
        const double w = weight[k];
        V f = DG4DIV(dual[j], scale);
        V value = DG4MUL(DG4SET(two_sigma * w), f), f2 = DG4MUL(f, f);
        V conjugate = DG4DIV(DG4MUL(DG4SET((two_sigma * sigma) * w), f2),
                             DG4ADD(one, _mm256_sqrt_pd(DG4SUB(one, f2))));
        V prod = DG4MUL(value, DG4SET(ridge[k]));
        xx = DG4ADD(xx, DG4MUL(x[j], value));
        zz = DG4ADD(zz, DG4MUL(z[j], value));
        dy = DG4ADD(dy, prod);
        cc = DG4ADD(cc, conjugate);
        absdy = DG4ADD(absdy, DG4ABS(prod));
        if (!DG4FIN(conjugate) || !DG4FIN(prod)) return 0;
    }
    V source = DG4MUL(DG4ABS(xx), DG4SET(high));
    V drift = DG4MUL(DG4ABS(zz), DG4SET(fraction * high));
    V value = DG4SUB(DG4SUB(DG4SUB(dy, cc), source), drift);
    V error = DG4MUL(DG4SET(1e-7), DG4ADD(DG4ADD(DG4ADD(DG4ADD(one, absdy), cc), source), drift));
    if (!DG4FIN(value) || !DG4FIN(error)) return 0;
    V bounded = DG4DIV(_mm256_max_pd(DG4SUB(value, error), zero), DG4SET(weight_sum));
    if (!DG4FIN(bounded)) return 0;
    _mm256_storeu_pd(lower, bounded);
    return 1;
}
#undef DG4ADD
#undef DG4SUB
#undef DG4MUL
#undef DG4DIV
#undef DG4SET
#undef DG4ABS
#undef DG4FIN
#ifdef _MSC_VER
#pragma warning(pop)
#endif
