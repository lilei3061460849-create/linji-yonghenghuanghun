"""总则的整数计算；使用精确整数，保留大数与负数边界。"""
from math import isqrt


def ceil_div(numerator: int, denominator: int) -> int:
    return -(-numerator // denominator)


def ceil_sqrt(value: int) -> int:
    lower = isqrt(value)
    return lower + (lower * lower < value)
