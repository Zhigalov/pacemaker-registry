(() => {
  const filterKeys = ['city', 'organizer_id', 'date_from', 'date_to'];
  const statusLinks = document.querySelectorAll('.event-status-filter a');

  function copyFilters(target, source) {
    for (const key of filterKeys) {
      const value = source.get(key);
      if (value) target.set(key, value);
      else target.delete(key);
    }
  }

  function updateStatusLinks(query) {
    for (const link of statusLinks) {
      const url = new URL(link.href);
      copyFilters(url.searchParams, query);
      link.href = url;
    }
  }

  const controls = document.querySelector('[data-events-controls]');
  if (!controls) {
    updateStatusLinks(new URLSearchParams(location.search));
    return;
  }
  const input = controls.querySelector('#event-search');
  const filters = filterKeys.map(key => controls.querySelector(`[name="${key}"]`));
  const [city, organizer, dateFrom, dateTo] = filters;
  const reset = controls.querySelector('[data-events-reset]');
  const sort = controls.querySelector('[data-events-sort]');
  const summary = sort.querySelector('summary');
  const sortLabel = sort.querySelector('[data-sort-label]');
  const options = Array.from(sort.querySelectorAll('[data-sort-key]'));
  const status = controls.querySelector('[data-events-status]');
  const list = document.querySelector('#events-list');
  const empty = document.querySelector('[data-events-empty]');
  const normalize = value => value.toLocaleLowerCase('ru').replaceAll('ё', 'е');
  const collator = new Intl.Collator('ru', { sensitivity: 'base', numeric: true });
  const sortComparators = {
    rating: (a, b) => b.rating - a.rating,
    participants: (a, b) => b.participants - a.participants,
    date: (a, b) => b.date.localeCompare(a.date),
  };
  const rows = Array.from(list.querySelectorAll('[data-event-row]'), row => ({
    row,
    name: normalize(row.querySelector('[data-event-name]').textContent),
    participants: Number(row.dataset.participants),
    rating: Number(row.dataset.teamRating || '-1'),
    city: row.dataset.city,
    organizerId: row.dataset.organizerId,
    date: row.querySelector('time')?.dateTime || '',
  }));

  function sortEvents() {
    const key = options.find(option => option.getAttribute('aria-pressed') === 'true').dataset.sortKey;
    const compare = sortComparators[key];
    rows.sort((a, b) => compare?.(a, b) || collator.compare(a.name, b.name));
    list.append(...rows.map(({ row }) => row));
  }

  function filterEvents() {
    const words = normalize(input.value).trim().split(/\s+/).filter(Boolean);
    const invalidRange = dateFrom.value && dateTo.value && dateFrom.value > dateTo.value;
    let visible = 0;
    for (const event of rows) {
      const { row, name, date } = event;
      row.hidden = (city.value && event.city !== city.value)
        || (organizer.value && event.organizerId !== organizer.value)
        || (dateFrom.value && (!date || date < dateFrom.value))
        || (dateTo.value && (!date || date > dateTo.value))
        || !words.every(word => name.includes(word));
      if (!row.hidden) visible += 1;
    }
    empty.hidden = visible > 0;
    empty.textContent = invalidRange ? 'Дата «по» должна быть не раньше даты «с».' : 'По этому запросу соревнований нет.';
    status.textContent = invalidRange ? empty.textContent : `Показано соревнований: ${visible} из ${rows.length}.`;
    reset.hidden = !input.value && !filters.some(field => field.value);
  }

  function restoreFilters() {
    const query = new URLSearchParams(location.search);
    const selectedCity = query.get(city.name);
    if (selectedCity && !Array.from(city.options).some(option => option.value === selectedCity)) {
      city.add(new Option(selectedCity, selectedCity));
    }
    for (const field of filters) field.value = query.get(field.name) || '';
    updateStatusLinks(query);
    filterEvents();
  }

  function changeFilters() {
    const url = new URL(location.href);
    copyFilters(url.searchParams, new URLSearchParams(filters.map(field => [field.name, field.value])));
    history.replaceState(history.state, '', url);
    updateStatusLinks(url.searchParams);
    filterEvents();
  }

  controls.hidden = false;
  input.addEventListener('input', filterEvents);
  for (const field of filters) field.addEventListener('input', changeFilters);
  reset.addEventListener('click', () => {
    input.value = '';
    for (const field of filters) field.value = '';
    input.focus();
    changeFilters();
  });
  for (const option of options) {
    option.addEventListener('click', () => {
      for (const other of options) other.setAttribute('aria-pressed', String(other === option));
      sortLabel.textContent = option.textContent;
      sortEvents();
      sort.open = false;
      summary.focus();
    });
  }
  sort.addEventListener('keydown', event => {
    if (event.key === 'Escape' && sort.open) {
      event.preventDefault();
      sort.open = false;
      summary.focus();
    }
  });
  sort.addEventListener('focusout', event => {
    if (event.relatedTarget && !sort.contains(event.relatedTarget)) sort.open = false;
  });
  document.addEventListener('click', event => {
    if (!sort.contains(event.target)) sort.open = false;
  });
  window.addEventListener('pageshow', restoreFilters);
  sortEvents();
  restoreFilters();
})();
