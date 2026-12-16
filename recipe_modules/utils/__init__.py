# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import collections
import datetime
import functools
import operator
from collections.abc import Iterable
from dataclasses import dataclass

from recipe_engine import recipe_api

from RECIPE_MODULES.recipe_engine import step as step_module, time as time_module

from .api import UtilsApi as API


@dataclass
class DEPS(recipe_api.RecipeScriptApi):
    step: step_module.API
    time: time_module.API


# We store top-level util functions in __init__.py rather than api.py to make
# them slightly less verbose to import.
# Example: `from RECIPE_MODULES.fuchsia.utils import pluralize`


def pluralize(
    singular: str,
    items_or_count: int | collections.abc.Sized,
    plural: str | None = None,
) -> str:
    """Conditionally pluralizes a noun with its count.

    Examples:
      plural('cat', 1) == '1 cat'
      plural('cat', 2) == '2 cats'
      plural('mouse', 2, plural='mice') == '2 mice'
      plural('animal', ['cat', 'mouse']) == '2 animals'

    Args:
      singular (str): The singular form of the noun.
      items_or_count (int or iterable): Count to use to pluralize the noun. If
        iterable, the length of the iterable will be used as the count.
      plural (str or None): Plural form of the noun; should be specified for
        irregular nouns whose plural form isn't as simple as appending an 's'
        to the singular form.
    """
    if isinstance(items_or_count, collections.abc.Sized):
        count = len(items_or_count)
    else:
        count = items_or_count

    if count == 1:
        noun = singular
    else:
        noun = plural if plural else singular + "s"
    return f"{int(count)} {noun}"


def product(nums: Iterable[int | float]) -> int | float:
    return functools.reduce(operator.mul, nums)


def nice_duration(duration: int | datetime.timedelta) -> str:
    """Returns a human-readable duration.

    For example: 3605 seconds => '1h 5s'

    Args:
        duration: An integer number of seconds or a timedelta to stringify.
    """
    seconds = (
        duration.total_seconds()
        if isinstance(duration, datetime.timedelta)
        else duration
    )

    units = [
        ("d", 24),
        ("h", 60),
        ("m", 60),
        ("s", 1),
    ]

    result_parts = []
    divisor = product(unit_size for _, unit_size in units)
    for i, (unit_abbrev, unit_size) in enumerate(units):
        count, seconds = divmod(seconds, divisor)
        if count > 0:
            result_parts.append(f"{int(count)}{unit_abbrev}")
        elif i == len(units) - 1 and not result_parts:
            seconds = round(seconds, 1)
            if seconds == 0:
                result_parts.append(f"0{unit_abbrev}")
            else:
                result_parts.append(f"{seconds:.1f}{unit_abbrev}")
        divisor /= unit_size

    return " ".join(result_parts)


__all__ = ["API", "DEPS"]
