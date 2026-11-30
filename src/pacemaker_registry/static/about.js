function openLinkedSection() {
  const target = document.getElementById(location.hash.slice(1));
  const section = target?.closest('.about-page > details');
  if (!section) return;
  section.open = true;
  target.scrollIntoView();
}

openLinkedSection();
window.addEventListener('hashchange', openLinkedSection);
