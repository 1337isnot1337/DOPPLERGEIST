// Optional CUDA backend for the DOPPLERGEIST emission-time solver.
// Derived from _native_acoustic.c (Cinna Davis, PolyForm Noncommercial 1.0.0).
// Compile with --fmad=false. Never use fast math or reassociate the cubic.
// Each thread solves one receive time using the same order as the C extension.
// Only epochs in [2^30,2^31) are sent here. At these epochs every correction
// below 1e-7 rounds to an unchanged time (clamped at the lower boundary), so
// the global tolerance exit cannot precede a change in any active lane.
template<int width>
__device__ __forceinline__ bool evaluate(const double *coef, const double *knots,
                                         int m, double value, int &i, double *v) {
    if (!(value >= knots[0] && value <= knots[m])) return false;
    if (!(i >= 0 && value >= knots[i] && (value < knots[i+1] || i+1 == m))) {
        int lo = 0, hi = m-1;
        while (lo < hi) {
            int mid = (lo + hi) / 2;
            if (value < knots[mid + 1]) hi = mid;
            else lo = mid + 1;
        }
        i = lo;
    }
    double x = value - knots[i], z = 1.0;
    #pragma unroll
    for (int j = 0; j < width; ++j) v[j] = 0.0;
    #pragma unroll
    for (int k = 0; k < 4; ++k) {
        #pragma unroll
        for (int j = 0; j < width; ++j)
            v[j] = v[j] + coef[((3-k)*m+i)*width+j] * z;
        z *= x;
    }
    return true;
}
__device__ __forceinline__ double clip(double t, double a, double b) {
    return t < a ? a : (t > b ? b : t);
}
__device__ __forceinline__ double range(const double *v, const double *obs,
                                         double &dx, double &dy, double &dz) {
    dx=v[0]-obs[0]; dy=v[1]-obs[1]; dz=v[2]-obs[2];
    return sqrt((dx*dx + dy*dy) + dz*dz);
}
extern "C" __global__ void dg_solve(const double *__restrict__ requests,
                                     double *__restrict__ results) {
    const double *data = requests + (int)requests[2*blockIdx.y];
    double *out = results + (int)requests[2*blockIdx.y+1];
    // A negative count identifies an outer sum of starts and ridge times.
    // Epoch addition must happen in binary64, exactly as in receive_grid.
    bool grid = data[0] < 0.0;
    int n = (int)fabs(data[0]), m = (int)data[1], pm = grid ? m : (int)data[2];
    int idx = blockIdx.x*blockDim.x + threadIdx.x;
    if (idx >= n) return;
    // Zero is impossible for a successful physical solve. Any zero in the
    // factor row sends the whole request back through the original C path.
    out[idx] = 0.0;
    double origin=data[3], start=data[4], end=data[5], c=data[6];
    const double *observer=data+9, *times=data+12, *packed, *px;
    double t, v[6], dx, dy, dz;
    int interval = -1;
    if (grid) {
        int columns=(int)data[2], rows=n/columns;
        t = times[idx/columns] + times[rows+(idx%columns)];
        if (!(t >= 1073741824.0 && t < 2147483648.0)) return;
        packed=times+rows+columns;
        px=packed+24*m;
        if (!evaluate<6>(packed,px,m,clip(t,start,end)-origin,interval,v)) return;
    } else {
        const double *p=times+n, *x=p+12*m;
        packed=x+m+1;
        px=packed+24*pm;
        t = times[idx];
        if (!(t >= 1073741824.0 && t < 2147483648.0)) return;
        if (!evaluate<3>(p,x,m,clip(t,start,end)-origin,interval,v)) return;
    }
    double estimate = t - range(v,observer,dx,dy,dz)/c;
    if (!isfinite(estimate)) return;
    double tau = clip(estimate,start,end), radial, distance, correction;
    interval = -1;
    #pragma unroll 1
    for (int k=0; ; ++k) {
        if (!evaluate<6>(packed,px,pm,tau-origin,interval,v)) return;
        distance = range(v,observer,dx,dy,dz);
        radial = (((0.0 + dx*v[3]) + dy*v[4]) + dz*v[5]) / distance;
        double derivative = 1.0 + radial/c;
        if (!(derivative > 0.0) || !isfinite(derivative)) return;
        correction = ((tau-t) + distance/c)/derivative;
        if (!isfinite(correction)) return;
        if (k == 10) break; // final evaluation after ten Newton updates
        estimate = tau - correction;
        if (!isfinite(estimate)) return;
        double updated = clip(estimate,start,end);
        if (updated == tau) break;
        tau = updated;
    }
    double denominator = c+radial;
    double factor = c/denominator;
    if (!isfinite(factor) || !isfinite(denominator)) return;
    if (t < data[7] || t > data[8]) {
        factor = tau = distance = __longlong_as_double(0x7ff8000000000000LL);
    } else if (fabs(correction) > 9.5367431640625e-7) return; // 4 ULPs
    out[idx+n] = tau;
    if (!grid) out[idx+2*n] = distance;
    out[idx] = factor;
}
