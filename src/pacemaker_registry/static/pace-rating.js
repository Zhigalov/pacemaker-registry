document.querySelectorAll('[data-pace-rating], [data-pace-widget]').forEach(form => {
  const editable = form.matches('[data-pace-rating]');
  const defaults = JSON.parse(form.querySelector('[data-pace-defaults]').textContent);
  const fields = editable ? Object.fromEntries(Object.keys(defaults).map(key => [key, form.querySelector(`[name="${key}"]`)])) : {};
  const chart = form.querySelector('[data-pace-chart]');
  const readout = form.querySelector('[data-readout]');
  const observations = window.resultChartMarkers?.read(form) || [];
  const state = form.querySelector('[data-save-state]');
  const slider = form.querySelector('[data-pace-curve]');
  const toggle = form.querySelector('[data-splits-toggle]');
  const settings = form.querySelector('#pace-settings');
  const formula = form.querySelector('[data-pace-formula]');
  const advanced = form.querySelector('[data-pace-advanced]');
  const summary = form.querySelector('[data-pace-summary]');
  const hint = readout.textContent;
  const splitsStatus = form.querySelector('[data-splits-status]');
  const submit = form.querySelector('[type=submit]');
  const clamp = window.ratingChart.clamp;
  const round = (v, digits = 0) => Number(v.toFixed(digits));
  const format = v => v.toLocaleString('ru-RU', {maximumFractionDigits: 1});
  let config = {...defaults}, extent, inspected = 0;
  const x = seconds => 52 + seconds / extent * 700;
  const y = window.ratingChart.y;
  const secondsAt = position => clamp((position - 52) / 700 * extent, 0, extent);
  const scoreAt = position => clamp(10 - (position - 26) / 23.2, 0, 10);

  const score = seconds => window.ratingModels.pace(seconds, config);
  function element(tag, attrs, parent, text) {
    const node = window.ratingChart.element(tag, attrs, text);
    parent.append(node);
    return node;
  }

  function readFields() {
    if (!editable) return true;
    const c = Object.fromEntries(Object.entries(fields).map(([key, input]) => [key, input.valueAsNumber]));
    const valid = Object.values(c).every(Number.isFinite)
      && 0 <= c.tolerance && c.tolerance < c.checkpoint && c.checkpoint < c.bad && c.bad <= 600
      && .1 <= c.bad_score && c.bad_score <= c.checkpoint_score && c.checkpoint_score <= 10
      && 1 <= c.decay && c.decay <= 300 && .5 <= c.curve && c.curve <= 3;
    fields.bad.setCustomValidity(valid ? '' : 'Границы должны возрастать, а баллы — убывать. Проверьте настройки темпа.');
    summary.hidden = !valid;
    if (!valid) {
      state.textContent = 'Проверьте границы и баллы. Отклонения должны расти слева направо, а баллы — снижаться.';
      return false;
    }
    config = c;
    slider.value = c.curve;
    return true;
  }

  function syncFields() {
    Object.entries(config).forEach(([key, value]) => { fields[key].value = value; });
    fields.bad.setCustomValidity('');
    slider.value = config.curve;
    summary.hidden = false;
    state.textContent = 'Есть несохранённые изменения оценки темпа.';
  }

  function inspect(seconds) {
    inspected = clamp(seconds, 0, extent);
    const value = score(inspected);
    window.ratingChart.hover(chart, x(inspected), value);
    readout.textContent = `Отклонение ±${format(inspected)} с/км → ${value.toLocaleString('ru-RU', {minimumFractionDigits: 2, maximumFractionDigits: 2})} балла`;
  }

  function clearHover() {
    chart.querySelector('[data-hover]').setAttribute('hidden', '');
    readout.textContent = hint;
  }

  function drawControls(grid, handles) {
    const {unit, gap, grip} = window.ratingChart.boundaries(chart, grid, handles);
    const center = clamp(x(config.checkpoint), gap * 1.5, 800 - gap * 1.5);
    const left = clamp(x(config.tolerance), gap / 2, center - gap);
    const right = clamp(x(config.bad), center + gap, 800 - gap / 2);
    const deviation = value => value ? '±' + format(value) : '0';
    element('text', {x: 52, y: 26 - 10 * unit}, grid, 'Целевой темп · 0 с/км');
    grip('tolerance', x(config.tolerance), left, 'var(--score-green)', 'Допуск, с/км', deviation(config.tolerance));
    grip('checkpoint', x(config.checkpoint), center, 'var(--warning)', 'Хорошо, с/км', deviation(config.checkpoint));
    grip('bad', x(config.bad), right, 'var(--danger)', 'Плохо, с/км', deviation(config.bad));
    summary.querySelector('[data-tolerance]').textContent = config.tolerance
      ? 'до ±' + format(config.tolerance) + ' с/км включительно' : 'ровно в целевом темпе';
    summary.querySelector('[data-checkpoint]').textContent = '±' + format(config.checkpoint) + ' с/км · ' + format(config.checkpoint_score) + ' из 10';
    summary.querySelector('[data-bad]').textContent = '±' + format(config.bad) + ' с/км и больше';
  }

  function render(rescale = true) {
    if (rescale) extent = Math.ceil(Math.max(10, config.bad + 1.3 * config.decay,
      ...observations.map(point => Math.abs(point.deviation) * 1.1)));
    const [zones, grid, curves, handles] = window.ratingChart.grid(chart);
    [[0, config.tolerance, 'var(--score-green)'], [config.tolerance, config.bad, 'var(--warning)'], [config.bad, extent, 'var(--danger)']].forEach(([from, to, fill]) => {
      element('rect', {x: x(from), y: 26, width: x(to) - x(from), height: 232, fill, opacity: 0.09}, zones);
    });
    if (!editable) {
      const step = Math.max(5, Math.ceil(extent / (chart.clientWidth < 600 ? 4 : 8) / 5) * 5);
      for (let t = 0; t <= extent; t += step) {
        element('text', {x: x(t), y: 309, 'text-anchor': 'middle'}, grid, t ? '±' + format(t) : '0');
      }
    }
    const line = (points, color) => element('path', {
      d: points.map(([t, value], i) => `${i ? 'L' : 'M'}${x(t)},${y(value)}`).join(' '),
      fill: 'none', stroke: color, 'stroke-width': 3,
    }, curves);
    line([[0, 10], [config.tolerance, 10]], 'var(--score-green)');
    line([[config.tolerance, 10], [config.checkpoint, config.checkpoint_score], [config.bad, config.bad_score]], 'var(--warning)');
    const points = [[config.bad, config.bad_score]];
    for (let px = x(config.bad) + 2; px < 752; px += 2) {
      const t = secondsAt(px); points.push([t, score(t)]);
    }
    points.push([extent, score(extent)]);
    line(points, 'var(--danger)');
    if (!chart.querySelector('[data-hover]').hasAttribute('hidden')) inspect(inspected);
    if (observations.length) window.resultChartMarkers.render(chart, observations, x, y, readout, true);
    if (!editable) return;
    drawControls(grid, handles);
    if (!advanced.open) return;
    for (const [edge, color] of [['checkpoint', 'var(--warning)'], ['bad', 'var(--danger)']]) {
      const key = edge + '_score';
      const handle = element('circle', {cx: x(config[edge]), cy: y(config[key]), r: 9, fill: color,
        class: 'event-handle', 'data-handle': key}, handles);
      element('title', {}, handle, 'Баллы на границе: ' + format(config[key]));
    }
    const probe = interaction.drag?.key === 'decay' ? interaction.drag.probe : config.bad + config.decay;
    element('rect', {x: x(probe) - 7, y: y(score(probe)) - 7, width: 14, height: 14, rx: 2, fill: 'var(--danger)', class: 'event-handle', 'data-handle': 'decay'}, handles);
  }

  const interaction = window.ratingChart.interact(chart, {
    start(event) {
      const key = event.target.closest('[data-handle]')?.dataset.handle;
      if (!editable || !toggle.checked || !key || !readFields()) return null;
      const start = window.ratingChart.position(chart, event);
      return {key, probe: config.bad + config.decay, offset: x(config[key]) - start.x};
    },
    move(point, drag) {
      if (editable && !drag && point.y > 258) {
        const grip = chart.querySelector('.rating-grip:hover');
        if (grip) inspect(config[grip.dataset.handle]);
        else clearHover();
        return;
      }
      if (drag) {
        const t = round(secondsAt(point.x + drag.offset));
        const value = round(scoreAt(point.y), 1);
        switch (drag.key) {
          case 'tolerance': config.tolerance = clamp(t, 0, config.checkpoint - 1); break;
          case 'checkpoint': config.checkpoint = clamp(t, config.tolerance + 1, config.bad - 1); break;
          case 'bad': config.bad = clamp(t, config.checkpoint + 1, 600); break;
          case 'checkpoint_score': config.checkpoint_score = clamp(value, config.bad_score, 10); break;
          case 'bad_score': config.bad_score = clamp(value, .1, config.checkpoint_score); break;
          case 'decay':
            config.decay = clamp(round((drag.probe - config.bad) / (-Math.log(clamp(scoreAt(point.y) / config.bad_score, .000001, .999999))) ** (1 / config.curve)), 1, 300); break;
        }
        syncFields(); render(false);
        inspect(drag.key === 'decay' ? drag.probe : config[drag.key.replace('_score', '')]);
      } else inspect(round(secondsAt(point.x)));
    },
    end() { render(); clearHover(); },
    keys: ['ArrowLeft', 'ArrowRight', 'Home', 'End'],
    step: key => inspect(key === 'Home' ? 0 : key === 'End' ? extent : inspected + (key === 'ArrowLeft' ? -1 : 1)),
  });
  readFields();
  render();
  window.ratingChart.observe(chart, () => { if (!interaction.drag) render(); });
  if (!editable) return;
  window.ratingChart.revealInvalid(form);
  if (advanced.querySelector(':invalid')) advanced.open = true;
  chart.addEventListener('pointerleave', clearHover);
  formula.addEventListener('toggle', () => { if (formula.open) render(); });
  advanced.addEventListener('toggle', () => render());
  function syncToggle() {
    settings.disabled = !toggle.checked;
    settings.inert = !toggle.checked;
    splitsStatus.textContent = toggle.checked
      ? 'При достаточных данных темп даёт 40% итоговой оценки.'
      : 'Итоговая оценка считается только по финишу.';
  }
  toggle.addEventListener('change', () => {
    syncToggle();
    if (!toggle.checked) formula.open = false;
    state.textContent = 'Есть несохранённые изменения учёта отсечек.';
  });
  syncToggle();
  Object.values(fields).forEach(input => {
    if (input.value && input.validity.valid) input.value = input.valueAsNumber;
    input.addEventListener('input', () => {
      if (readFields()) { state.textContent = 'Есть несохранённые изменения оценки темпа.'; render(); }
    });
  });
  slider.addEventListener('input', () => { fields.curve.value = slider.value; fields.curve.dispatchEvent(new Event('input')); });
  form.querySelector('[data-reset-pace]').addEventListener('click', () => { config = {...defaults}; syncFields(); render(); });
  if (submit) {
    form.addEventListener('submit', event => {
      if (toggle.checked && (!readFields() || !form.reportValidity())) { event.preventDefault(); return; }
      submit.disabled = true; submit.textContent = 'Сохраняем…';
    });
  }
  window.addEventListener('pageshow', () => {
    syncToggle();
    if (submit) { submit.disabled = false; submit.textContent = 'Сохранить темп'; }
  });
});
