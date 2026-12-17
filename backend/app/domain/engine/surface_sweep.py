"""Closed cutter-approach envelope for an exposed patch of a triangle mesh."""

import numpy as np
from numpy.typing import NDArray


def sweep_mesh(
    vertices: NDArray[np.float64],
    faces: NDArray[np.int_],
    direction: NDArray[np.float64],
    stop: float,
) -> tuple[NDArray[np.float32], NDArray[np.uint32]]:
    """Extrude a part patch towards the stock boundary, along tool access."""
    used, remapped = np.unique(faces.ravel(), return_inverse=True)
    bottom = vertices[used]
    top = bottom + (stop - bottom @ direction)[:, None] * direction
    triangles = remapped.reshape(-1, 3)
    count = len(bottom)
    edges = np.stack((triangles, np.roll(triangles, -1, axis=1)), axis=2).reshape(-1, 2)
    _, indexes, counts = np.unique(
        np.sort(edges, axis=1), return_index=True, return_counts=True, axis=0
    )
    a, b = edges[indexes[counts == 1]].T
    walls = np.vstack(
        (
            np.column_stack((a, b, b + count)),
            np.column_stack((a, b + count, a + count)),
        )
    )
    return (
        np.vstack((bottom, top)).astype(np.float32),
        np.vstack((triangles[:, ::-1], triangles + count, walls)).astype(np.uint32),
    )
