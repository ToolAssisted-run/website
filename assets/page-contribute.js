// Both panels are readable without JavaScript. Enhance them into a pair
// of mutually exclusive disclosures, preserving the public #points link.
const controls = document.getElementById('contrib-info-controls');
const buttons = Array.from(controls.querySelectorAll('button'));

function show(id) {
  for (const button of buttons) {
    const panel = document.getElementById(button.getAttribute('aria-controls'));
    const open = panel.id === id;
    panel.hidden = !open;
    button.setAttribute('aria-expanded', String(open));
  }
}

for (const button of buttons) {
  button.addEventListener('click', () => {
    const id = button.getAttribute('aria-controls');
    const next = button.getAttribute('aria-expanded') === 'true' ? null : id;
    show(next);
    if (location.hash === '#points' && next !== 'points') {
      history.replaceState(null, '', location.pathname + location.search);
    }
  });
}

function followHash() {
  if (location.hash === '#points') {
    show('points');
    document.getElementById('points').scrollIntoView();
  }
}

show(null);
controls.hidden = false;
followHash();
window.addEventListener('hashchange', followHash);
// A same-page link can be activated even when the fragment is unchanged.
for (const link of document.querySelectorAll('a[href="#points"]')) {
  link.addEventListener('click', () => show('points'));
}
