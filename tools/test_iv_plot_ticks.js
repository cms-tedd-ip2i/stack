function niceStep(range, count){
    if (!(range > 0)) { return 1; }
    var raw = range / count;
    var mag = Math.pow(10, Math.floor(Math.log(raw) / Math.LN10));
    var norm = raw / mag;
    var step;
    // Rounding breakpoints, not ceilings: picking the next step UP whenever
    // norm just exceeded 1 chose 200 for a 509 uA range and left the axis
    // with three labels.  1.5 / 3 / 7 round to the nearest nice number
    // instead, which keeps five or six divisions across the range.
    if (norm < 1.5)      { step = 1; }
    else if (norm < 3)   { step = 2; }
    else if (norm < 7)   { step = 5; }
    else                 { step = 10; }
    return step * mag;
  }

  function fmt(value, step){
    if (step >= 1)    { return value.toFixed(0); }
    if (step >= 0.1)  { return value.toFixed(1); }
    if (step >= 0.01) { return value.toFixed(2); }
    return value.toPrecision(2);
  }

  function ticks(max, count, lo, hi, negative){
    var step = niceStep(max, count);
    var out = [];
    // 1e-9 guards the last tick against falling off through float error.
    for (var v = 0; v <= max + 1e-9; v += step) {
      out.push({
        pos: (lo + (hi - lo) * (v / max)).toFixed(1),
        label: (negative && v > 0 ? '-' : '') + fmt(v, step)
      });
      if (out.length > 40) { break; }
    }
    return out;
  }

  var X0 = 70, X1 = 680, Y0 = 300, Y1 = 20;
var fails = 0;
function check(name, cond, extra){
  if (!cond) { fails++; console.log("FAIL " + name + (extra ? "  " + extra : "")); }
  else { console.log("ok   " + name + (extra ? "  " + extra : "")); }
}

// X axis for a 600 V scan
var xs = ticks(600, 6, X0, X1, true);
check("600 V gives several labelled ticks", xs.length >= 5 && xs.length <= 9,
      "n=" + xs.length + " labels=" + xs.map(function(t){return t.label;}).join(","));
check("600 V ticks are round hundreds",
      xs.every(function(t){ return /^(0|-\d+00)$/.test(t.label); }),
      xs.map(function(t){return t.label;}).join(","));
check("first tick sits on the Y axis", Math.abs(xs[0].pos - X0) < 0.05, "pos=" + xs[0].pos);
check("ticks never leave the frame",
      xs.every(function(t){ return t.pos >= X0 - 0.05 && t.pos <= X1 + 0.05; }));
check("ticks increase left to right",
      xs.every(function(t, i){ return i === 0 || Number(t.pos) > Number(xs[i-1].pos); }));
check("only zero is unsigned", xs[0].label === "0" && xs[1].label.charAt(0) === "-");

// Y axis, small currents (a good module) and large ones (a trip)
var small = ticks(1.87, 5, Y0, Y1, false);
check("1.87 uA gets readable decimals", small.length >= 4,
      small.map(function(t){return t.label;}).join(","));
check("small ticks are not all zero",
      small.filter(function(t){ return t.label !== "0"; }).length >= 3,
      small.map(function(t){return t.label;}).join(","));
var big = ticks(509, 5, Y0, Y1, false);
check("509 uA gets at least 5 round ticks", big.length >= 5,
      big.map(function(t){return t.label;}).join(","));
check("Y ticks run upward (smaller y pixel for larger value)",
      Number(big[big.length-1].pos) < Number(big[0].pos),
      "first=" + big[0].pos + " last=" + big[big.length-1].pos);
check("Y first tick sits on the X axis", Math.abs(big[0].pos - Y0) < 0.05);

// degenerate inputs must not hang or explode
check("zero range is survivable", ticks(0, 5, Y0, Y1, false).length >= 1);
check("tiny range is survivable", ticks(0.004, 5, Y0, Y1, false).length >= 1,
      ticks(0.004, 5, Y0, Y1, false).map(function(t){return t.label;}).join(","));
check("tick count is always bounded", ticks(1e7, 6, X0, X1, true).length <= 41);

console.log(fails ? ("\n" + fails + " FAILURES") : "\nall tick checks passed");
process.exit(fails ? 1 : 0);
