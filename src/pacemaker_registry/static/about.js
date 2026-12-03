function openLinkedSection() {
  const target = document.getElementById(location.hash.slice(1));
  const section = target?.closest('.about-section > details');
  if (!section) return;
  section.open = true;
  target.scrollIntoView();
}

openLinkedSection();
window.addEventListener('hashchange', openLinkedSection);

let activeStatus;
let clearStatus;
document.querySelectorAll('[data-copy-section]').forEach(link => {
  const status = link.nextElementSibling;
  link.addEventListener('click', async event => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    try {
      await navigator.clipboard.writeText(link.href);
      clearTimeout(clearStatus);
      if (activeStatus) activeStatus.textContent = '';
      activeStatus = status;
      status.textContent = 'Ссылка скопирована';
      clearStatus = setTimeout(() => { status.textContent = ''; }, 2500);
    } catch {
      window.prompt('Скопируйте ссылку на раздел', link.href);
    }
  });
});
