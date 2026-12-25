import pytest

from safari_view import crop_rect


def test_page_only_with_fractional_origin_and_retina_scale():
    assert crop_rect((-120.5, 10, 679.5, 610), (-120.2, 98.2, 670.9, 600.6), (1600, 1200)) == (1, 177, 1582, 1181)


@pytest.mark.parametrize(
    "page, size",
    [
        ((0, 0, 800, 600), (800, 600)),
        ((-1, 90, 800, 600), (800, 600)),
        ((0, 90, 801, 600), (800, 600)),
        ((0, 90, 800, 602), (800, 600)),
        ((0, 90, 800, 600), (800, 700)),
        ((0, 90, 800, 600), (0, 0)),
        ((2.2, 90, 2.6, 600), (800, 600)),
        ((0, 90, float("nan"), 600), (800, 600)),
    ],
)
def test_reject_toolbar_overflow_or_invalid_scale(page, size):
    assert crop_rect((0, 0, 800, 600), page, size) is None
