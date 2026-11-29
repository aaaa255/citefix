"""Holdout-inspired regressions for printed reference formats."""

import unittest

from citefix.textutil import parse_reference


class RandomReferenceStyleTest(unittest.TestCase):
    def test_extra_stop_after_et_al_is_ignored(self):
        raw = ("Doe JA, Li Y, Wang W, et al.. Temperature profiles under variable operating conditions. "
               "J Heat Trans. 2021, 44:3001.")
        self.assertEqual(parse_reference(raw).title, "Temperature profiles under variable operating conditions")

    def test_quoted_venue_before_a_volume_and_quoted_title(self):
        raw = ('S.S. Doe, J.D. Li, "Ecological Entomology." 36, '
               '"Activity and abundance of bumble bees near Crested Butte." 511 (2011)')
        self.assertEqual(parse_reference(raw).title, "Activity and abundance of bumble bees near Crested Butte")
