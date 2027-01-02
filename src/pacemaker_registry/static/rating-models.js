/* Pure chart calculations. Kept independent of DOM for Python/JS parity tests. */
(function(root) {
  function finish(t, c) {
    if (t >= c.left_good && t <= c.right_good) return 10;
    const left = t < c.left_good, side = left ? 'left' : 'right';
    const good = c[side + '_good'], bad = c[side + '_bad'];
    const width = Math.abs(good - bad), edge = c[side + '_score'];
    if (width > 0 && (left ? t >= bad : t <= bad)) {
      return 10 - (10 - edge) * Math.abs(t - good) / width;
    }
    return (width > 0 ? edge : 10) * Math.exp(-Math.min(700,
      (Math.abs(t - bad) / c[side + '_decay']) ** c[side + '_curve']));
  }

  // Results use whole seconds. Both endpoints of the green interval score 10.
  function finishRanges({left_bad, left_good, right_good, right_bad}) {
    const signed = n => n < 0 ? "−" + Math.abs(n) : n > 0 ? "+" + n : "0";
    const range = (a, b) => a === b ? signed(a) + " с" : "от " + signed(a) + " до " + signed(b) + " с";
    const normal = [];
    if (left_bad < left_good) normal.push(range(left_bad, left_good - 1));
    if (right_bad > right_good) normal.push(range(right_good + 1, right_bad));
    return {
      excellent: range(left_good, right_good),
      normal: normal.join(" и ") || "Зона отключена",
      bad: "раньше " + signed(left_bad) + " с или позже " + signed(right_bad) + " с",
    };
  }

  function pace(seconds, c) {
    const d = Math.abs(seconds);
    if (d <= c.tolerance) return 10;
    if (d <= c.checkpoint) return 10 - (10 - c.checkpoint_score) * (d - c.tolerance) / (c.checkpoint - c.tolerance);
    if (d <= c.bad) return c.checkpoint_score - (c.checkpoint_score - c.bad_score) * (d - c.checkpoint) / (c.bad - c.checkpoint);
    return c.bad_score * Math.exp(-Math.min(700, ((d - c.bad) / c.decay) ** c.curve));
  }

  const models = {finish, finishRanges, pace};
  if (typeof module !== 'undefined' && module.exports) module.exports = models;
  else root.ratingModels = models;
})(globalThis);
