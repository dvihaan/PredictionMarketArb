// The results table of the page. Task 5 adds sorting, filtering, pages, CSV and Excel; for now this holds `formatValue`,
// which turns one DuckDB (Arrow) value into display text. tests/test_infra.py runs the part between the markers below in
// Node, so keep that part free of `export` and of imports (the export is after the end marker).

// formatValue-begin (tested in tests/test_infra.py)
// Turns one DuckDB/Arrow value into display text, using the column's Arrow type name:
// dates arrive as epoch milliseconds, HUGEINT/DECIMAL as objects, BIGINT as BigInt, lists as Arrow rows.
function formatValue(v, type = "") {
  if (v === null || v === undefined) return "";
  if (/^Date/.test(type)) return new Date(Number(v)).toISOString().slice(0, 10);
  if (/^Timestamp/.test(type)) {
    let ms = Number(v);
    if (Math.abs(ms) > 1e17) ms /= 1e6; else if (Math.abs(ms) > 1e14) ms /= 1e3;   // ns or us -> ms
    return new Date(ms).toISOString().replace("T", " ").replace("Z", "");
  }
  if (typeof v === "bigint") return v.toString();
  if (/^Decimal/.test(type)) {
    // HUGEINT sums and DECIMALs arrive as Arrow DecimalBigNum objects. String(v) gives the unscaled digits;
    // toJSON() would give them wrapped in quote characters (checked against apache-arrow 17).
    const s = String(v), m = /^Decimal\[\d+e\+?(\d+)\]/.exec(type);
    const scale = m ? Number(m[1]) : 0;
    if (scale > 0 && /^-?\d+$/.test(s)) {
      const neg = s.startsWith("-"), digits = (neg ? s.slice(1) : s).padStart(scale + 1, "0");
      return (neg ? "-" : "") + digits.slice(0, -scale) + "." + digits.slice(-scale);
    }
    return s;
  }
  if (typeof v === "object") {
    const j = typeof v.toJSON === "function" ? v.toJSON() : v;
    if (typeof j === "string") return j.replace(/^"(.*)"$/, "$1");
    return JSON.stringify(j, (k, x) => typeof x === "bigint" ? x.toString() : x);
  }
  return String(v);
}
// formatValue-end

export { formatValue };
