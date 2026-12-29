"""An ECL date block spanning two months ("30-02", "November-December") is the first day of the first
month; across the new year, where one year is shown for two, the date is left empty."""
import pytest

from services.scrapers import economy_common as ec


@pytest.mark.parametrize("day,month,expected", [("30-02", "November-December", "2026-11-30"),
                                                ("28-01", "June-July", "2026-06-28"),
                                                ("16-22", "May", "2026-05-16"),
                                                ("28-03", "December-January", None)])
def test_the_first_day_of_a_range(day, month, expected):
    html = (f'<div class="ecl-content-item"><div class="ecl-date-block"><span class="ecl-date-block__day">{day}</span>'
            f'<abbr class="ecl-date-block__month" title="{month}">x</abbr><span class="ecl-date-block__year">2026</span>'
            f'</div><div class="ecl-content-block__title"><a href="/e_en">An event</a></div></div>')
    [(_, _, when, _)] = ec._parse_ecl_cards(html, "https://x.europa.eu")
    assert (when and str(when.date())) == expected
