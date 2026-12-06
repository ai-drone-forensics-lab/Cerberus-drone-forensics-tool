"""Check prefix millisecond precision and source-order reset handling."""
import unittest
from plugins.hover_x1_pro.log_clock import elapsed_microseconds,record_order_segments
from cerberus_engine.normalization.conversions import elapsed_seconds,ConversionError


class LogClockTests(unittest.TestCase):
    def test_three_fractional_millisecond_digits_are_microseconds(self):
        self.assertEqual(elapsed_microseconds('5117.594'),5117594)
        self.assertEqual(elapsed_seconds('5117.594',unit='ms',allow_numeric_string=True),5.117594)
        self.assertEqual(elapsed_microseconds('0.000'),0)

    def test_strings_need_explicit_approval_and_complete_tokens(self):
        with self.assertRaises(ConversionError):elapsed_seconds('5117.594',unit='ms')
        for token in (' 1.0','1ms','NaN','1e3','-1.0','1.0001',True):
            with self.subTest(token=token),self.assertRaises(ValueError):elapsed_microseconds(token)

    def test_small_reverse_writes_keep_order_but_reboot_splits_the_scope(self):
        values=[5000000,4999900,5100000,100000,200000]
        self.assertEqual(list(record_order_segments(values)),[0,0,0,1,1])
        self.assertEqual(values,[5000000,4999900,5100000,100000,200000])


if __name__=='__main__':unittest.main()
