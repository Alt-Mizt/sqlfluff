"""Tests for the Rust LT01 dispatch."""

from unittest import mock

import pytest

from sqlfluff.core import FluffConfig, Linter
from sqlfluff.core.parser.rust_parser import _HAS_RUST_PARSER

if _HAS_RUST_PARSER:
    import sqlfluffrs


def _lint(sql, enabled, layout=""):
    config = FluffConfig.from_string(
        "[sqlfluff]\ndialect=ansi\nrules=LT01\nuse_rust_parser=True\n"
        f"use_rust_rules={enabled}\n{layout}"
    )
    result = Linter(config=config).lint_string(sql, fix=True)
    return [v.to_dict() for v in result.get_violations()], result.fix_string()[0]


def _lint_native(sql, layout):
    """Check that each reflow pass ran natively, without Python fallback."""
    native = sqlfluffrs.reflow_respace
    calls = []

    def checked_respace(*args):
        result = native(*args)
        calls.append(result)
        return result

    with mock.patch("sqlfluffrs.reflow_respace", side_effect=checked_respace):
        output = _lint(sql, True, layout)
    assert calls and all(result is not None for result in calls)
    return output


@pytest.mark.skipif(not _HAS_RUST_PARSER, reason="Rust parser not available")
def test_lt01_rust_dispatch_and_fallback():
    """Rust runs only when enabled and a declined result falls back to Python."""
    sql = "select  a,b from t"
    expected = _lint(sql, False)
    with mock.patch(
        "sqlfluffrs.reflow_respace", wraps=sqlfluffrs.reflow_respace
    ) as spy:
        assert _lint(sql, True) == expected
        assert spy.called
    with mock.patch("sqlfluffrs.reflow_respace", return_value=None) as spy:
        assert _lint(sql, True) == expected
        assert spy.called
    with mock.patch("sqlfluffrs.reflow_respace") as spy:
        assert _lint(sql, False) == expected
        assert not spy.called


@pytest.mark.skipif(not _HAS_RUST_PARSER, reason="Rust parser not available")
@pytest.mark.parametrize(
    "sql,layout",
    [
        ("select  a,b from t  \n", ""),
        (
            "select a as x,\n    long_name  as y\nfrom t\n",
            "[sqlfluff:layout:type:alias_expression]\n"
            "spacing_before=align\nalign_within=select_clause\n",
        ),
    ],
)
def test_lt01_rust_parity(sql, layout):
    """Compare violations, fixes and fixed SQL with native reflow."""
    assert _lint(sql, True, layout) == _lint(sql, False, layout)


@pytest.mark.skipif(not _HAS_RUST_PARSER, reason="Rust parser not available")
@pytest.mark.parametrize("space", ["source", "templated", "auto"])
@pytest.mark.parametrize("indent_unit", ["space", "tab"])
@pytest.mark.parametrize("spacing_before", ["align", "align_indent"])
def test_lt01_rust_alignment_groups(space, indent_unit, spacing_before):
    """Multiple columns, nested scopes and template coordinates retain parity."""
    sql = (
        "select\n"
        "\ta as first, long_name as second,\n"
        "\t{{ 'longer_name' }} as third, b as fourth,\n"
        "\t(select x as inner_a, longer as inner_b) as outer_a,\n"
        "\t'é' as last\n"
        "from t\n"
    )
    layout = (
        "[sqlfluff:layout:type:alias_expression]\n"
        f"spacing_before={spacing_before}\nalign_within=select_clause\n"
        f"align_scope=bracketed\nalignment_coordinate_space={space}\n"
        f"[sqlfluff:indentation]\nindent_unit={indent_unit}\ntab_space_size=4\n"
    )
    expected = _lint(sql, False, layout)
    assert _lint_native(sql, layout) == expected
    if spacing_before == "align_indent":
        fixed = expected[1]
        assert _lint(fixed, False, layout) == ([], fixed)
        assert _lint_native(fixed, layout) == ([], fixed)


@pytest.mark.skipif(not _HAS_RUST_PARSER, reason="Rust parser not available")
@pytest.mark.parametrize(
    "sql,coordinate,expected",
    [
        (
            "select\n    a+bc as x,\n    z as y\nfrom t\n",
            "auto",
            "select\n    a + bc  as x,\n    z       as y\nfrom t\n",
        ),
        # The inserted gap shares a source offset with the end of the bracket.
        (
            "select\n    abs( b )as x,\n    d as y\nfrom t\n",
            "source",
            "select\n    abs(b)  as x,\n    d       as y\nfrom t\n",
        ),
    ],
)
def test_lt01_rust_align_indent_after_inline_fixes(sql, coordinate, expected):
    """Both aliases reach offset 12 in one fix, including earlier inline edits."""
    _check_alignment(sql, expected, coordinate, "align_indent", "space")


@pytest.mark.skipif(not _HAS_RUST_PARSER, reason="Rust parser not available")
@pytest.mark.parametrize("coordinate", ["auto", "source"])
@pytest.mark.parametrize(
    "expression,spacing,unit,pad_x,pad_y",
    [
        ("a{#yo#}b", "align_indent", "space", " " * 4, " " * 11),
        ("a{#yo#}b", "align", "tab", "\t", "\t" * 3),
        ("a{#text#}{{ 'b' }}", "align_indent", "space", " " * 2, " " * 19),
        ("a{#text#}{{ 'b' }}", "align", "tab", "\t", "\t" * 5),
    ],
)
def test_lt01_rust_alignment_overlapping_source(
    coordinate, expression, spacing, unit, pad_x, pad_y
):
    """A placeholder inside an identifier counts once, including its prefix."""
    sql = f"select\n    {expression} as x,\n    b as y\nfrom t"
    expected = f"select\n    {expression}{pad_x}as x,\n    b{pad_y}as y\nfrom t"
    _check_alignment(sql, expected, coordinate, spacing, unit)


def _check_alignment(sql, expected, coordinate, spacing, unit):
    layout = (
        "[sqlfluff:layout:type:alias_expression]\n"
        f"spacing_before={spacing}\nalign_within=select_clause\n"
        f"align_scope=bracketed\nalignment_coordinate_space={coordinate}\n"
        f"[sqlfluff:indentation]\nindent_unit={unit}\ntab_space_size=4\n"
    )
    violations, fixed = _lint(sql, False, layout)
    assert _lint_native(sql, layout) == (violations, fixed)
    assert fixed == expected
    assert _lint(fixed, False, layout) == ([], fixed)
    assert _lint_native(fixed, layout) == ([], fixed)


@pytest.mark.skipif(not _HAS_RUST_PARSER, reason="Rust parser not available")
def test_lt01_rust_alignment_wide_select():
    """Every alias in a large group is aligned to the same target."""
    names = [f"field_{i}" for i in range(120)]
    sql = "select\n" + ",\n".join(f"    {name} as c{i}" for i, name in enumerate(names))
    expected = "select\n" + ",\n".join(
        f"    {name.ljust(9)} as c{i}" for i, name in enumerate(names)
    )
    layout = (
        "[sqlfluff:layout:type:alias_expression]\n"
        "spacing_before=align\nalign_within=select_clause\n"
        "align_scope=bracketed\n"
    )
    calls = []
    native = sqlfluffrs.reflow_respace

    def checked_respace(*args):
        result = native(*args)
        calls.append(result)
        return result

    with mock.patch("sqlfluffrs.reflow_respace", side_effect=checked_respace):
        _, fixed = _lint(sql, True, layout)
    assert calls and all(result is not None for result in calls)
    assert fixed == expected
    assert _lint(fixed, True, layout)[1] == fixed


@pytest.mark.skipif(not _HAS_RUST_PARSER, reason="Rust parser not available")
def test_lt01_rust_alignment_template_loop():
    """Repeated source positions in template loops retain Python's behavior."""
    sql = (
        "select\n"
        "{% for x in ['a', 'long_name'] %}\n"
        "    {{ x }} as col_{{ x }},\n"
        "{% endfor %}\n"
        "    z as last\n"
        "from t\n"
    )
    layout = (
        "[sqlfluff:layout:type:alias_expression]\n"
        "spacing_before=align\nalign_within=select_clause\n"
        "align_scope=bracketed\n"
    )
    expected = _lint(sql, False, layout)
    calls = []
    native = sqlfluffrs.reflow_respace

    def checked_respace(*args):
        result = native(*args)
        calls.append(result)
        return result

    with mock.patch("sqlfluffrs.reflow_respace", side_effect=checked_respace):
        assert _lint(sql, True, layout) == expected
    assert calls and all(result is not None for result in calls)
