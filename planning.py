"""Conservative preflight clarification for requests with missing measures."""

import re
import unicodedata
from hashlib import sha256
from pathlib import Path

POLICY_SHA256 = sha256(Path(__file__).read_bytes()).hexdigest()


def clarification_for_question(question):
    text = unicodedata.normalize("NFKC", question).casefold()
    persian = bool(re.search(r"[\u0600-\u06ff]", text))
    airport = re.search(r"\bairports?\b|فرودگاه", text)
    ranking = re.search(r"\b(most|top|busiest|highest)\b|بیشترین|پرتردد", text)
    movement = re.search(r"\b(departing|arriving)\b|خروج|ورود|عازم", text)
    unit = re.search(
        r"\b(flights?|passengers?|tickets?|people|travell?ers?|aircraft|planes?)\b"
        r"|پرواز|مسافر|هواپیما|بلیت|بلیط",
        text,
    )
    if airport and ranking and movement and not unit:
        return (
            "منظور شما فرودگاه‌هایی با بیشترین پرواز است یا بیشترین مسافر؟ لطفاً مشخص کنید کدام را باید بشمارم."
            if persian
            else "Do you mean airports with the most flights or the most passengers? Please specify which should be counted."
        )
    analytics = re.search(
        r"\b(analytics|analysis|insights|statistics)\b|تحلیل|آمار", text
    )
    metric = re.search(
        r"\b(counts?|number|how many|sums?|totals?|averages?|means?|minimum|maximum|"
        r"min|max|revenue|sales|amounts?|delays?|fares?|prices?|occupancy|load factor|"
        r"percentages?|rates?|ratios?|duration|lead time)\b"
        r"|تعداد|مجموع|میانگین|درآمد|مبلغ|تأخیر|تاخیر|قیمت|نرخ|نسبت|حداقل|حداکثر",
        text,
    )
    if analytics and not metric:
        return (
            "کدام شاخص‌ها و چه نوع گروه‌بندی مدنظر شماست؟ مثلاً تعداد، مجموع مبلغ، میانگین یا آمار روزانه."
            if persian
            else "Which metrics would you like, and how should they be grouped? For example, counts, total amounts, averages, or a daily breakdown."
        )
    return None
