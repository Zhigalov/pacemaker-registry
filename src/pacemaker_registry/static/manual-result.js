const manualForm = document.querySelector('[data-manual-result]');
if (manualForm) {
  const eventSelect = manualForm.elements.event_id;
  const teamRequirement = document.querySelector('[data-team-requirement]');
  const pacemakerSelect = manualForm.elements.pacemaker_id;
  const distanceInput = manualForm.elements.distance_km;
  let newDistance = distanceInput.value;

  function showFields(selector, visible) {
    manualForm.querySelectorAll(selector).forEach(label => {
      label.hidden = !visible;
      label.querySelector('input').disabled = !visible;
    });
  }

  function updateEventFields() {
    if (teamRequirement) teamRequirement.hidden = eventSelect.selectedOptions[0]?.hasAttribute('data-published');
    showFields('[data-new-event]', eventSelect.value === '0');
    const distance = eventSelect.dataset.distance || eventSelect.selectedOptions?.[0]?.dataset.distance;
    distanceInput.readOnly = Boolean(distance);
    distanceInput.value = distance || newDistance;
  }

  function updatePacemakerFields() {
    showFields('[data-new-pacemaker]', pacemakerSelect.value === '0');
  }

  distanceInput.addEventListener('input', () => { newDistance = distanceInput.value; });
  eventSelect.addEventListener('change', updateEventFields);
  pacemakerSelect.addEventListener('change', updatePacemakerFields);
  updateEventFields();
  updatePacemakerFields();

  const list = manualForm.querySelector('[data-checkpoint-list]');
  const template = manualForm.querySelector('[data-checkpoint-template]');
  const addButton = manualForm.querySelector('[data-add-checkpoint]');
  if (list && template && addButton) {
    const limit = Number(manualForm.dataset.maxCheckpoints);
    function updateLimit() {
      addButton.disabled = list.children.length >= limit;
    }
    addButton.addEventListener('click', () => {
      if (list.children.length >= limit) return;
      list.append(template.content.cloneNode(true));
      list.lastElementChild.querySelector('input').focus();
      updateLimit();
    });
    list.addEventListener('click', event => {
      const remove = event.target.closest('[data-remove-checkpoint]');
      if (!remove) return;
      const row = remove.closest('.manual-checkpoint');
      const next = row.nextElementSibling || row.previousElementSibling;
      row.remove();
      (next?.querySelector('[data-remove-checkpoint]') || addButton).focus();
      updateLimit();
    });
    updateLimit();
  }
}
document.getElementById('result-title')?.scrollIntoView({block: 'start'});
