import unittest


class Probe(unittest.TestCase):
    def test_controlled_failure(self):
        self.fail("Controlled CI probe for issue 6")
