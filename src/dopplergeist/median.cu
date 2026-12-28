// One thread per output bin. Frequency is the first axis, time the second.
// A 32-way bitonic network selects element 15 from 31 nearest-edge samples
// and a maximum sentinel. No interpolation or floating-point math.
template <typename Word>
__device__ __forceinline__ void select_median(
    const Word *input, Word *output, unsigned rows, unsigned cols) {
    const unsigned index = blockIdx.x * blockDim.x + threadIdx.x;
    if (index >= rows * cols) return;
    const int row = index / cols;
    const unsigned col = index % cols;
    const Word sign = Word(1) << (8 * sizeof(Word) - 1);
    Word keys[32];
    #pragma unroll
    for (int k = 0; k < 31; k++) {
        int r = min(int(rows) - 1, max(0, row + k - 15));
        Word bits = input[r * cols + col];
        // Map finite IEEE values to monotonic unsigned keys. Negative numbers
        // run in the opposite direction. The inverse recovers the exact bits.
        keys[k] = bits ^ ((bits & sign) ? ~Word(0) : sign);
    }
    keys[31] = ~Word(0);
    #pragma unroll
    for (int width = 2; width <= 32; width *= 2) {
        #pragma unroll
        for (int step = width / 2; step; step /= 2) {
            #pragma unroll
            for (int i = 0; i < 32; i++) {
                int j = i ^ step;
                if (j > i) {
                    Word a = keys[i], b = keys[j];
                    keys[i] = (i & width) ? max(a, b) : min(a, b);
                    keys[j] = (i & width) ? min(a, b) : max(a, b);
                }
            }
        }
    }
    Word key = keys[15];
    output[index] = key ^ ((key & sign) ? sign : ~Word(0));
}

extern "C" __global__ void median31f(
    const unsigned *input, unsigned *output, unsigned rows, unsigned cols) {
    select_median(input, output, rows, cols);
}

extern "C" __global__ void median31d(
    const unsigned long long *input, unsigned long long *output, unsigned rows, unsigned cols) {
    select_median(input, output, rows, cols);
}
