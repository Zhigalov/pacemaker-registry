document.querySelectorAll("[data-rating-widget]").forEach(form => {
  const editable = form.matches("[data-event-rating]");
  let defaults = JSON.parse(form.querySelector("[data-rating-config]").textContent);
  const draft = form.closest("[data-draft-settings]");
  const keys = Object.keys(defaults);
  const fields = editable ? Object.fromEntries(keys.map(key => [key, form.querySelector(`[name="${key}"]`)])) : {};
  const svg = form.querySelector("[data-event-chart]");
  const readout = form.querySelector("[data-readout]");
  const hint = readout.textContent;
  const observations = window.resultChartMarkers?.read(form) || [];
  const state = form.querySelector("[data-save-state]");
  const advanced = form.querySelector("[data-finish-advanced]");
  const summary = form.querySelector("[data-finish-summary]");
  const boundaries = ["left_bad", "left_good", "right_good", "right_bad"];
  const colors = ["var(--danger)", "var(--warning)", "var(--score-green)", "var(--warning)", "var(--danger)"];
  let config = defaults;
  let selectedSecond = 0;
  let extent = 180;
  const clamp = window.ratingChart.clamp;
  const format = n => n === 0 ? "0 с" : (n > 0 ? "+" : "−") + Math.abs(n) + " с";
  const y = window.ratingChart.y;
  // One affine mapping everywhere, including during drags: no artificial kinks.
  function x(t) {
    return 52 + (t + extent) / (2 * extent) * 700;
  }
  function seconds(px) {
    return -extent + (px - 52) / 700 * 2 * extent;
  }
  const rating = t => window.ratingModels.finish(t, config);
  const element = window.ratingChart.element;
  function valid() {
    if (!editable) return true;
    return keys.every(key => fields[key].value !== "" && fields[key].validity.valid)
      && config.left_bad <= config.left_good && config.left_good <= 0
      && config.right_good >= 0 && config.right_good <= config.right_bad;
  }
  function readConfig() {
    if (!editable) return true;
    config = Object.fromEntries(keys.map(key => [key, Number(fields[key].value)]));
    summary.hidden = !valid();
    if (summary.hidden) {
      state.textContent = "Проверьте границы и значения: зоны должны идти слева направо.";
      svg.setAttribute("aria-invalid", "true");
      return false;
    }
    svg.removeAttribute("aria-invalid");
    return true;
  }
  function render(rescale = true) {
    if (!readConfig()) return;
    if (rescale) {
      extent = Math.max(90, -config.left_bad + config.left_decay * 2,
        config.right_bad + config.right_decay * 2,
        ...observations.map(point => Math.abs(point.deviation) * 1.1));
    }
    const [zones, grid, curves, handles] = window.ratingChart.grid(svg);
    const stops = [-extent, ...boundaries.map(key => config[key]), extent];
    for (let i = 0; i < 5; i++) {
      zones.append(element("rect", {x: x(stops[i]), y: 26, width: Math.max(0, x(stops[i + 1]) - x(stops[i])), height: 232, fill: colors[i], opacity: 0.09}));
      const points = [];
      // Yellow/green are exact straight lines; only exponentials need sampling.
      const steps = i > 0 && i < 4 ? 1 : Math.max(2, Math.ceil(x(stops[i + 1]) - x(stops[i])));
      for (let j = 0; j <= steps; j++) {
        const t = stops[i] + (stops[i + 1] - stops[i]) * j / steps;
        points.push(x(t) + "," + y(rating(t)));
      }
      if (stops[i] !== stops[i + 1]) curves.append(element("polyline", {points: points.join(" "), fill: "none", stroke: colors[i], "stroke-width": 3}));
    }
    if (!editable) {
      drawTicks(grid);
      if (observations.length) window.resultChartMarkers.render(svg, observations, x, y, readout);
      return;
    }
    drawBoundaries(grid, handles);
    for (const [zone, text] of Object.entries(window.ratingModels.finishRanges(config))) {
      summary.querySelector(`[data-${zone}]`).textContent = text;
    }
    if (advanced.open) drawAdvanced(handles);
  }
  function drawTicks(grid) {
    const compact = svg.getBoundingClientRect().width < 600;
    const tickStep = compact ? Math.ceil(extent / 3 / 15) * 15
      : extent <= 150 ? 15 : Math.ceil(extent / 6 / 15) * 15;
    const ticks = [];
    for (let t = -Math.floor(extent / tickStep) * tickStep; t <= extent; t += tickStep) ticks.push(t);
    let lastX = -Infinity;
    [...new Set(ticks)].sort((a,b) => a-b).forEach(t => {
      const px = x(t);
      if (px - lastX < 28) return;
      lastX = px;
      grid.append(element("text", {x: px, y: 309, "text-anchor": "middle"}, Math.round(t)));
    });
  }
  function drawBoundaries(grid, handles) {
    // Keep grips and labels apart even for a zero-width zone. Only their
    // positions move; the lines and curve stay on the true time scale.
    const unit = clamp(800 / svg.getBoundingClientRect().width, 0.8, 3);
    const gap = 62 * unit;
    const left = clamp(x(config.left_good), gap * 1.5, x(0) - gap / 2);
    const right = clamp(x(config.right_good), x(0) + gap / 2, 800 - gap * 1.5);
    const centers = [
      clamp(x(config.left_bad), gap / 2, left - gap), left,
      right, clamp(x(config.right_bad), right + gap, 800 - gap / 2),
    ];
    const cy = 258 + 20 * unit;
    svg.setAttribute("viewBox", "0 " + (26 - 28 * unit) + " 800 " + (232 + 82 * unit));
    svg.style.setProperty("--chart-font", 13 * unit + "px");
    grid.append(element("text", {x: x(0), y: 26 - 10 * unit, "text-anchor": "middle"}, "Флаг · 0 с"));
    grid.append(element("line", {x1: x(0), x2: x(0), y1: 26, y2: 258, "stroke-dasharray": "2 3"}));
    const labels = ["Начало левой жёлтой зоны", "Начало допуска", "Конец допуска", "Конец правой жёлтой зоны"];
    boundaries.forEach((key, i) => {
      const px = x(config[key]), cx = centers[i];
      const color = i === 0 || i === 3 ? colors[1] : colors[2];
      const text = format(config[key]);
      grid.append(element("line", {x1: px, x2: px, y1: 26, y2: 258, "stroke-dasharray": "4 4"}));
      const handle = element("g", {"data-handle": key, class: "finish-grip", color});
      handle.append(
        element("title", {}, labels[i] + ": " + text),
        element("line", {x1: px, y1: 258, x2: cx, y2: cy, stroke: color, "stroke-width": 1.5 * unit}),
        element("rect", {x: cx - gap / 2, y: 258, width: gap, height: 52 * unit, fill: "transparent"}),
        element("circle", {cx, cy, r: 9 * unit, fill: color, class: "event-handle"}),
        element("text", {x: cx, y: cy + 24 * unit, "text-anchor": "middle"}, text)
      );
      handles.append(handle);
    });
  }
  function drawAdvanced(handles) {
    ["left", "right"].forEach(side => {
      if (config[side + "_bad"] !== config[side + "_good"]) {
        const scoreHandle = element("circle", {cx: x(config[side + "_bad"]), cy: y(config[side + "_score"]), r: 9, fill: colors[1], "data-handle": side + "_score", class: "event-handle"});
        scoreHandle.append(element("title", {}, "Баллы на границе: " + config[side + "_score"]));
        handles.append(scoreHandle);
      }
      const t = interaction.drag?.key === side + "_decay" ? interaction.drag.second
        : config[side + "_bad"] + (side === "left" ? -1 : 1) * config[side + "_decay"];
      const handle = element("rect", {x: x(t) - 7, y: y(rating(t)) - 7, width: 14, height: 14, rx: 2, fill: colors[0], "data-handle": side + "_decay", "data-second": t, class: "event-handle"});
      handle.append(element("title", {}, "Резкость экспоненты: " + (side === "left" ? "раньше цели" : "позже цели")));
      handles.append(handle);
    });
    form.querySelectorAll("[data-curve-slider]").forEach(slider => { slider.value = config[slider.dataset.curveSlider + "_curve"]; });
  }
  function clearHover() {
    svg.querySelector("[data-hover]").setAttribute("hidden", "");
    readout.textContent = hint;
  }
  function changed(rescale = true) {
    if (rescale) clearHover();
    render(rescale);
    if (valid()) state.textContent = draft ? "Есть несохранённые изменения." : "Есть несохранённые изменения. Нажмите «Сохранить формулу».";
  }
  if (editable) {
    svg.addEventListener("pointerleave", clearHover);
    advanced.addEventListener("toggle", () => render());
    keys.forEach(key => {
      const field = fields[key];
      if (field.value && field.validity.valid) field.value = Number(field.value);
      field.addEventListener("input", () => changed());
    });
    if (advanced.querySelector(":invalid")) advanced.open = true;
    (draft || form).addEventListener("invalid", event => {
      const settings = event.target.closest(".draft-rating-settings");
      if (settings) settings.open = true;
    }, true);
    form.querySelectorAll("[data-curve-slider]").forEach(slider => slider.addEventListener("input", () => {
      fields[slider.dataset.curveSlider + "_curve"].value = slider.value;
      changed();
    }));
    form.querySelector("[data-reset-rating]").addEventListener("click", () => {
      keys.forEach(key => { fields[key].value = defaults[key]; });
      changed();
    });
    if (draft) {
      const targetType = draft.elements.namedItem("target_time_type");
      const presets = JSON.parse(draft.querySelector("[data-draft-defaults]").textContent);
      if (targetType.value) defaults = presets[targetType.value];
      targetType.addEventListener("change", () => {
        if (!targetType.value) return;
        const usingDefaults = keys.every(key => Number(fields[key].value) === defaults[key]);
        defaults = presets[targetType.value];
        if (usingDefaults) {
          keys.forEach(key => { fields[key].value = defaults[key]; });
          changed();
        }
      });
    }
  }
  function show(t) {
    if (!valid()) return;
    selectedSecond = Math.round(clamp(t, -extent, extent));
    const score = rating(selectedSecond);
    readout.textContent = format(selectedSecond) + " · " + score.toFixed(2).replace(".", ",") + " балла";
    window.ratingChart.hover(svg, x(selectedSecond), score);
  }
  const interaction = window.ratingChart.interact(svg, {
    start(event) {
      const handle = event.target.closest('[data-handle]');
      if (!editable || !handle || !valid()) return null;
      const key = handle.dataset.handle;
      const offset = config[key] - seconds(window.ratingChart.position(svg, event).x);
      return {key, second: Number(handle.dataset.second), offset, initial: config};
    },
    move(p, drag) {
      if (drag) {
        const key = drag.key;
        if (boundaries.includes(key)) {
          const limits = {
            left_bad: [-600, config.left_good], left_good: [-600, 0],
            right_good: [0, 600], right_bad: [config.right_good, 600],
          };
          const second = clamp(seconds(p.x) + drag.offset, -extent, extent);
          const value = Math.round(clamp(second, ...limits[key]));
          fields[key].value = value;
          // A collapsed yellow interval must not trap the green grip at zero.
          if (key === "left_good") fields.left_bad.value = Math.min(value, drag.initial.left_bad);
          if (key === "right_good") fields.right_bad.value = Math.max(value, drag.initial.right_bad);
        } else if (key.endsWith("_score")) {
          fields[key].value = (Math.round(clamp(10 - (p.y - 26) / 23.2, 0.1, 10) * 10) / 10).toFixed(1);
        } else {
          const side = key.startsWith("left") ? "left" : "right";
          const edge = config[side + "_bad"];
          const base = edge === config[side + "_good"] ? 10 : config[side + "_score"];
          const ratio = clamp((10 - (p.y - 26) / 23.2) / base, 0.001, 0.999);
          fields[key].value = Math.round(clamp(Math.abs(drag.second - edge) / (-Math.log(ratio)) ** (1 / config[side + "_curve"]), 1, 300));
        }
        changed(false);
      }
      if (editable && !drag && p.y > 258) {
        const grip = svg.querySelector(".finish-grip:hover");
        if (grip) show(config[grip.dataset.handle]);
        else clearHover();
        return;
      }
      show(drag && boundaries.includes(drag.key) ? config[drag.key] : seconds(p.x));
    },
    end() { render(); clearHover(); },
    keys: ['ArrowLeft', 'ArrowRight'],
    step: key => show(selectedSecond + (key === 'ArrowRight' ? 1 : -1)),
  });
  if (editable && !draft) {
  form.addEventListener("submit", event => {
    if (!readConfig()) { event.preventDefault(); return; }
    form.querySelector('[type="submit"]').disabled = true;
    state.textContent = "Сохраняем…";
  });
  window.addEventListener("pageshow", () => {
    form.querySelector('[type="submit"]').disabled = false;
  });
  }
  render();
  window.ratingChart.observe(svg, () => { if (!interaction.drag) render(); });
});
