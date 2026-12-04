"""Two ordered affine transfers and bounded integer correction."""


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def transfer(matrix, offset, point):
    return [dot(row, point) + bias for row, bias in zip(matrix, offset)]


def solve(config):
    first, second = config['segments']
    a, b = first['A'], second['A']
    matrix = [[dot(row, column) for column in zip(*a)] for row in b]
    u, v = 1 - matrix[0][0], -matrix[0][1]
    w, t = -matrix[1][0], 1 - matrix[1][1]
    determinant = u * t - v * w
    result = {'matrix': matrix, 'determinant': determinant}
    if determinant == 0:
        return dict(result, status='UNSOLVABLE', reference_j=None, selected_j=None,
                    limited=None, coordinates=None, margins=None, outside_stations=None,
                    undefined_reason='SINGULAR_ID_MINUS_M')

    def candidate(j):
        bias = [first['b'][0] + j * config['g'], first['b'][1]]
        dx, da = transfer(b, second['b'], bias)
        z0 = [(t * dx - v * da) / determinant, (u * da - w * dx) / determinant]
        z1 = transfer(a, bias, z0)
        z2 = transfer(b, second['b'], z1)
        if z2 != z0:
            raise ArithmeticError('closed orbit verification failed')
        return [z0, z1, z2]

    candidates = {j: candidate(j) for j in range(-16, 17)}

    def order(j):
        return abs(candidates[j][0][0]), abs(j), j

    reference = min(candidates, key=order)
    selected = min(range(int(config['jmin']), int(config['jmax']) + 1), key=order)
    coordinates = candidates[selected]
    margins = [h - abs(z[0]) for h, z in zip(config['h'], coordinates)]
    outside = [i for i, margin in enumerate(margins) if margin < 0]
    return dict(result, status='APERTURE_LOSS' if outside else 'CLEAR', reference_j=reference,
                selected_j=selected, limited=reference != selected,
                correction_status='LIMITED' if reference != selected else 'UNLIMITED',
                coordinates=coordinates, margins=margins, outside_stations=outside)
