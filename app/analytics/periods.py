"""Calendar helpers of the analytics charts."""
from datetime import datetime, timedelta
from typing import List


def iso_weeks_in_range(start: datetime, end: datetime) -> List[str]:
    weeks = []
    current = start.date()
    current -= timedelta(days=current.weekday())
    end_date = end.date()
    while current <= end_date:
        weeks.append(current.strftime("%G-W%V"))
        current += timedelta(weeks=1)
    return weeks
