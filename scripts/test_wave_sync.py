"""Offline tests for the pure helpers in the invoice sync. No network, no keys.

Run: python scripts/test_wave_sync.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ["CONFIG_DIR"] = os.path.join(ROOT, "config")
sys.path.insert(0, os.path.join(ROOT, "src"))
import wave_audit as W  # noqa: E402
import wave_sync as X  # noqa: E402


def test_amounts_with_thousands_separators():
    assert W.num("1,250.50") == 1250.5
    assert W.num(None) == 0.0 and W.num("") == 0.0 and W.num("n/a") == 0.0


def test_business_tag():
    assert X.short("Acme Supply Co. LLC") == "Acme"
    assert X.short("Acme Roastery") == "Roastery"
    assert X.short("Northwind Trading Company") == "NTC"   # unknown business: initials


def test_product_line_from_items_or_campaign():
    assert X.product_line("10 House Reserve 5 lb bags", "") == "House Reserve"
    assert X.product_line("4 HR sampler", "") == "House Reserve"
    assert X.product_line("12 Breakfast Blend", "House Reserve cafes Q4") == "House Reserve"
    assert X.product_line("12 Breakfast Blend", "Grocers wave 1") == ""
    assert X.product_line("3 chrome fittings", "") == ""    # "hr" inside a word is not the line


def test_unissued_statuses_are_skipped():
    assert {"DRAFT", "SAVED"} == X.NOT_ISSUED


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
    print(f"{len(tests)} tests passed")
