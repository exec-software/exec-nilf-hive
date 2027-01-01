#ifndef NILF_HIVESPAN_H
#define NILF_HIVESPAN_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Submit 0..2048 spans in paint order. Each is four consecutive int32_t
 * words: x, y, positive length and an opaque tag. The caller supplies
 * 4 * count readable, aligned words, or a null pointer for an empty list.
 * Both dimensions are 1..16384. Coordinates and indices are zero-based.
 * Every span must fit on one row, even when hidden or outside the query.
 * Return the last covering index, -1 for background or -2 for invalid data.
 */
int64_t hivespan__owner(const int32_t *spans, int64_t count, int64_t width,
                        int64_t height, int64_t px, int64_t py);

#ifdef __cplusplus
}
#endif

#endif
