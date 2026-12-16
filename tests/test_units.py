import csv

from units import convert, load_table, range_flag, suggest, wvp_factor


# known conversions, worked out by hand
def test_wvp_g_mm_per_m2_day_kpa():
    assert abs(wvp_factor("g mm/m2 day kPa") - 1.1574e-11) / 1.1574e-11 < 1e-3


def test_wvp_scale_at_start():
    assert abs(wvp_factor("× 10−10 g·m/m2⋅Pa·s") - 1e-10) < 1e-20


def test_wvp_scale_without_times_sign():
    assert abs(wvp_factor("10−11 g m−1 s−1 Pa−1") - 1e-11) < 1e-21


def test_wvp_scale_at_end():
    assert abs(wvp_factor("(g*mm)/(m2*h*kPa)") - 2.7778e-10) / 2.7778e-10 < 1e-3


def test_transmission_rate_is_not_converted():
    assert wvp_factor("g/m2·day") is None


def test_unit_missing_pressure_is_not_converted():
    assert wvp_factor("× 10−9 (g/s·mm2)") is None


# simple properties
def test_thickness_micrometres():
    assert suggest("thickness", "μm") == (1e-3, "mm")


def test_tensile_kpa():
    assert suggest("tensile_strength", "kPa") == (1e-3, "MPa")


def test_force_per_width_is_not_tensile_strength():
    assert suggest("tensile_strength", "kN/m") == (None, None)


def test_blank_unit_is_not_converted():
    assert suggest("thickness", None) == (None, None)


# plausibility check
def test_range_flag_outside():
    assert range_flag("tensile_strength", 398.64) is not None


def test_range_flag_inside():
    assert range_flag("tensile_strength", 45.0) is None


# reviewed table: only rows marked convert are used
def test_table_uses_only_convert_rows(tmp_path):
    path = tmp_path / "units_table.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["property", "unit", "factor", "target", "decision"])
        writer.writerow(["thickness", "μm", "0.001", "mm", "convert"])
        writer.writerow(["tensile_strength", "kN/m", "", "", "skip"])
    table = load_table(path)
    assert convert(table, "thickness", "μm") == (0.001, "mm")
    assert convert(table, "tensile_strength", "kN/m") == (None, None)