/* Shared scalar arithmetic for generic strided and contiguous SIMD rows.
 * Included once per target with distinct function/access macros. Keep
 * each lane's operator order and pairwise_sum tree identical in both forms.
 */
static void DG_TARGET
DG_SOURCE_FIT(const Py_buffer *factor, const Py_buffer *u, const Py_buffer *y,
           const double *effective, double *scratch, Py_ssize_t count,
           double lower, double upper, double cap, double prior,
           double *f0, double *drift)
{
    *f0 = NAN;
    *drift = NAN;
    double *a_terms = scratch, *r_terms = scratch + count;
    double *b_terms = scratch + 2 * count, *d_terms = scratch + 3 * count;
    double *s_terms = scratch + 4 * count;

    double a, r, b, d, s;
#if DG_SIMD && defined(DG_LANES) && DG_LANES == 4
    if (cap != 0.0 && count >= 8 && count <= 128) {
        double sums[5];
        dg_normal_sums(factor->buf, u->buf, y->buf, effective, count, sums);
        a = sums[0];
        r = sums[1];
        b = sums[2];
        d = sums[3] + prior;
        s = sums[4];
        if (!(a > 0.0) || !dg_finite(a) || !dg_finite(r) || !dg_finite(prior)) return;
    } else
#endif
    {
        Py_ssize_t i = 0;
#if DG_SIMD
        for (; i + DG_LANES <= count; i += DG_LANES) {
            DG_VECTOR fi = DG_LOAD((const double *)factor->buf + i);
            DG_VECTOR ui = DG_LOAD((const double *)u->buf + i);
            DG_VECTOR yi = DG_LOAD((const double *)y->buf + i);
            DG_VECTOR wi = DG_LOAD(effective + i);
            DG_VECTOR factor2 = DG_MUL(fi, fi);
            DG_VECTOR wf = DG_MUL(wi, fi), wf2 = DG_MUL(wi, factor2);
            DG_STORE(a_terms + i, wf2);
            DG_STORE(r_terms + i, DG_MUL(wf, yi));
            if (cap != 0.0) {
                DG_STORE(b_terms + i, DG_MUL(wf2, ui));
                DG_STORE(d_terms + i, DG_MUL(wf2, DG_MUL(ui, ui)));
                DG_STORE(s_terms + i, DG_MUL(DG_MUL(wf, ui), yi));
            }
        }
#endif
        for (; i < count; ++i) {
            double fi = DG_VALUE(factor, i), ui = DG_VALUE(u, i), yi = DG_VALUE(y, i);
            double wi = effective[i], factor2 = fi * fi;
            double wf = wi * fi, wf2 = wi * factor2;
            a_terms[i] = wf2;
            r_terms[i] = wf * yi;
            if (cap != 0.0) {
                b_terms[i] = wf2 * ui;
                d_terms[i] = wf2 * (ui * ui);
                s_terms[i] = (wf * ui) * yi;
            }
        }
        a = 0.0 + pairwise_sum(a_terms, count);
        r = 0.0 + pairwise_sum(r_terms, count);
        if (!(a > 0.0) || !dg_finite(a) || !dg_finite(r) || !dg_finite(prior)) return;
        if (cap == 0.0) {
            *f0 = clip(r / a, lower, upper);
            *drift = 0.0;
            return;
        }

        b = 0.0 + pairwise_sum(b_terms, count);
        d = (0.0 + pairwise_sum(d_terms, count)) + prior;
        s = 0.0 + pairwise_sum(s_terms, count);
    }
    double determinant = a * d - b * b;
    if (!(determinant > 0.0) || !dg_finite(determinant) ||
        !dg_finite(b) || !dg_finite(d) || !dg_finite(s)) return;
    double unconstrained_f = (r * d - s * b) / determinant;
    double unconstrained_drift = (s * a - r * b) / determinant;
    if (!dg_finite(unconstrained_f) || !dg_finite(unconstrained_drift)) return;
    if (lower <= unconstrained_f && unconstrained_f <= upper && fabs(unconstrained_drift) <= cap) {
        *f0 = unconstrained_f;
        *drift = unconstrained_drift;
        return;
    }

    double candidate_f[4] = {lower, upper, 0.0, 0.0};
    double candidate_drift[4] = {
        clip((s - b * lower) / d, -cap, cap),
        clip((s - b * upper) / d, -cap, cap), -cap, cap
    };
    candidate_f[2] = clip((r - b * candidate_drift[2]) / a, lower, upper);
    candidate_f[3] = clip((r - b * candidate_drift[3]) / a, lower, upper);

    double best_cost = INFINITY;
    for (int candidate = 0; candidate < 4; ++candidate) {
        Py_ssize_t i = 0;
#if DG_SIMD
        DG_VECTOR candidate_frequency = DG_SET(candidate_f[candidate]);
        DG_VECTOR candidate_slope = DG_SET(candidate_drift[candidate]);
        for (; i + DG_LANES <= count; i += DG_LANES) {
            DG_VECTOR fi = DG_LOAD((const double *)factor->buf + i);
            DG_VECTOR ui = DG_LOAD((const double *)u->buf + i);
            DG_VECTOR yi = DG_LOAD((const double *)y->buf + i);
            DG_VECTOR residual = DG_SUB(DG_MUL(fi,
                DG_ADD(candidate_frequency, DG_MUL(candidate_slope, ui))), yi);
            DG_VECTOR residual2 = DG_MUL(residual, residual);
            DG_STORE(scratch + i, DG_MUL(DG_LOAD(effective + i), residual2));
        }
#endif
        for (; i < count; ++i) {
            double fi = DG_VALUE(factor, i), ui = DG_VALUE(u, i), yi = DG_VALUE(y, i);
            double residual = fi * (candidate_f[candidate] + candidate_drift[candidate] * ui) - yi;
            double residual2 = residual * residual;
            scratch[i] = effective[i] * residual2;
        }
        double cost = (0.0 + pairwise_sum(scratch, count)) +
            prior * (candidate_drift[candidate] * candidate_drift[candidate]);
        if (!dg_finite(cost)) {
            *f0 = NAN;
            *drift = NAN;
            return;
        }
        if (cost < best_cost) {
            best_cost = cost;
            *f0 = candidate_f[candidate];
            *drift = candidate_drift[candidate];
        }
    }
}

/* One numerical implementation serves scalar and batch entry points. The caller
 * owns the six scratch vectors, so a batch does not allocate them per clock. */
static int DG_TARGET
DG_FIT_ROW(const Py_buffer *views, Py_ssize_t count, double lower, double upper,
        double cap, double sigma, Py_ssize_t independent_samples,
        double *effective, double *output, FitWork *work)
{
    int valid = 1;
    for (Py_ssize_t i = 0; i < count; ++i) {
        double fi = DG_VALUE(&views[0], i), ui = DG_VALUE(&views[1], i);
        double yi = DG_VALUE(&views[2], i), wi = DG_VALUE(&views[3], i);
        if (!dg_finite(fi) || fi <= 0.0 || !dg_finite(ui) || !dg_finite(yi) ||
            !dg_finite(wi) || wi <= 0.0) {
            valid = 0;
            break;
        }
        effective[i] = wi;
    }
    if (!valid) return 0;

    double f0 = NAN, drift = NAN, loss = NAN, rmse = NAN, outlier_fraction = NAN;
    double *scratch = effective + count;
    double prior = cap == 0.0 ? 0.0 : scalar_square(2.0 * sigma / cap);
    double loss_scale = 2.0 * scalar_square(sigma);
    valid = 1;
    for (int iteration = 0; iteration < 6; ++iteration) {
        ++work->iterations;
        DG_SOURCE_FIT(&views[0], &views[1], &views[2], effective, scratch, count,
                   lower, upper, cap, prior, &f0, &drift);
        if (!dg_finite(f0) || !dg_finite(drift)) {
            valid = 0;
            break;
        }
        if (iteration == 5) break;
        Py_ssize_t i = 0;
#if DG_SIMD
        DG_VECTOR frequency = DG_SET(f0), slope = DG_SET(drift);
        DG_VECTOR scale = DG_SET(sigma), one = DG_SET(1.0);
        DG_VECTOR sign_bit = DG_SET(-0.0), maximum = DG_SET(DBL_MAX);
        for (; i + DG_LANES <= count; i += DG_LANES) {
            DG_VECTOR fi = DG_LOAD((const double *)views[0].buf + i);
            DG_VECTOR ui = DG_LOAD((const double *)views[1].buf + i);
            DG_VECTOR yi = DG_LOAD((const double *)views[2].buf + i);
            DG_VECTOR residual = DG_SUB(DG_MUL(fi,
                DG_ADD(frequency, DG_MUL(slope, ui))), yi);
            DG_VECTOR scaled = DG_DIV(residual, scale);
            if (DG_MASK(DG_LE(DG_ANDNOT(sign_bit, residual), maximum)) != ((1 << DG_LANES) - 1)) {
                valid = 0;
                break;
            }
            DG_VECTOR denominator = DG_SQRT(DG_ADD(one, DG_MUL(scaled, scaled)));
            DG_STORE(effective + i, DG_DIV(
                DG_LOAD((const double *)views[3].buf + i), denominator));
        }
        if (!valid) break;
#endif
        for (; i < count; ++i) {
            double residual = DG_VALUE(&views[0], i) * (f0 + drift * DG_VALUE(&views[1], i)) - DG_VALUE(&views[2], i);
            double scaled = residual / sigma;
            if (!dg_finite(residual)) {
                valid = 0;
                break;
            }
            effective[i] = DG_VALUE(&views[3], i) / sqrt(1.0 + scaled * scaled);
        }
        if (!valid) break;
    }
    if (valid) {
        double *loss_terms = scratch, *squared_terms = scratch + count;
        double *outlier_terms = scratch + 2 * count, *weight_terms = scratch + 3 * count;
        Py_ssize_t i = 0;
#if DG_SIMD
        DG_VECTOR frequency = DG_SET(f0), slope = DG_SET(drift);
        DG_VECTOR scale = DG_SET(sigma), one = DG_SET(1.0);
        DG_VECTOR loss_multiplier = DG_SET(loss_scale), outlier_limit = DG_SET(3.0 * sigma);
        DG_VECTOR sign_bit = DG_SET(-0.0);
        for (; i + DG_LANES <= count; i += DG_LANES) {
            DG_VECTOR fi = DG_LOAD((const double *)views[0].buf + i);
            DG_VECTOR ui = DG_LOAD((const double *)views[1].buf + i);
            DG_VECTOR yi = DG_LOAD((const double *)views[2].buf + i);
            DG_VECTOR wi = DG_LOAD((const double *)views[3].buf + i);
            DG_VECTOR residual = DG_SUB(DG_MUL(fi,
                DG_ADD(frequency, DG_MUL(slope, ui))), yi);
            DG_VECTOR scaled = DG_DIV(residual, scale);
            DG_VECTOR root = DG_SQRT(DG_ADD(one, DG_MUL(scaled, scaled)));
            DG_STORE(loss_terms + i, DG_MUL(
                DG_MUL(loss_multiplier, DG_SUB(root, one)), wi));
            DG_STORE(squared_terms + i, DG_MUL(DG_MUL(residual, residual), wi));
            DG_VECTOR outliers = DG_GT(DG_ANDNOT(sign_bit, residual), outlier_limit);
            DG_STORE(outlier_terms + i, DG_AND(outliers, wi));
            DG_STORE(weight_terms + i, wi);
        }
#endif
        for (; i < count; ++i) {
            double residual = DG_VALUE(&views[0], i) * (f0 + drift * DG_VALUE(&views[1], i)) - DG_VALUE(&views[2], i);
            double wi = DG_VALUE(&views[3], i), scaled = residual / sigma;
            loss_terms[i] = (loss_scale * (sqrt(1.0 + scaled * scaled) - 1.0)) * wi;
            squared_terms[i] = (residual * residual) * wi;
            outlier_terms[i] = fabs(residual) > 3.0 * sigma ? wi : 0.0;
            weight_terms[i] = wi;
        }
        double loss_sum = 0.0 + pairwise_sum(loss_terms, count);
        double squared_sum = 0.0 + pairwise_sum(squared_terms, count);
        double outlier_sum = 0.0 + pairwise_sum(outlier_terms, count);
        double weight_sum = 0.0 + pairwise_sum(weight_terms, count);
        double penalty = cap ? scalar_square(2.0 * sigma * drift / cap) /
                               (double)independent_samples : 0.0;
        loss = loss_sum / weight_sum;
        rmse = sqrt(squared_sum / weight_sum);
        outlier_fraction = outlier_sum / weight_sum;
        loss = -sqrt(loss + penalty);
        valid = dg_finite(loss) && dg_finite(rmse) && dg_finite(outlier_fraction);
    }
    output[0] = loss;
    output[1] = f0;
    output[2] = drift;
    output[3] = rmse;
    output[4] = outlier_fraction;
    return valid;
}
