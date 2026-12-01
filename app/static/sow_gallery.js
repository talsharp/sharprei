/*
 * Photo slider (Tools › SOW). Any element with data-gallery holds photo links
 * (<a href="big.jpg"><img></a>). Tapping one opens a full-screen viewer:
 * swipe left/right (phone), or the arrows / keyboard ← → (computer); Esc or ×
 * closes it. "2 / 9" shows where you are.
 */
(function () {
  var overlay, img, counter, items = [], index = 0, startX = null;

  function build() {
    overlay = document.createElement('div');
    overlay.className = 'gal-overlay';
    overlay.innerHTML = '<button type="button" class="gal-close" aria-label="Close">×</button>' +
      '<button type="button" class="gal-prev" aria-label="Previous photo">‹</button>' +
      '<img class="gal-img" alt="">' +
      '<button type="button" class="gal-next" aria-label="Next photo">›</button>' +
      '<div class="gal-count"></div>';
    document.body.appendChild(overlay);
    img = overlay.querySelector('.gal-img');
    counter = overlay.querySelector('.gal-count');
    overlay.querySelector('.gal-close').addEventListener('click', close);
    overlay.querySelector('.gal-prev').addEventListener('click', function (e) { e.stopPropagation(); go(-1); });
    overlay.querySelector('.gal-next').addEventListener('click', function (e) { e.stopPropagation(); go(1); });
    overlay.addEventListener('click', function (e) { if (e.target === overlay) close(); });
    overlay.addEventListener('touchstart', function (e) { startX = e.touches[0].clientX; }, {passive: true});
    overlay.addEventListener('touchend', function (e) {
      if (startX === null) return;
      var dx = e.changedTouches[0].clientX - startX;
      startX = null;
      if (Math.abs(dx) > 40) go(dx < 0 ? 1 : -1);
    });
    document.addEventListener('keydown', function (e) {
      if (!overlay.classList.contains('open')) return;
      if (e.key === 'Escape') close();
      else if (e.key === 'ArrowRight') go(1);
      else if (e.key === 'ArrowLeft') go(-1);
    });
  }

  function show() {
    img.src = items[index];
    counter.textContent = (index + 1) + ' / ' + items.length;
    overlay.classList.toggle('single', items.length < 2);
  }
  function go(step) { if (items.length < 2) return; index = (index + step + items.length) % items.length; show(); }
  function close() { overlay.classList.remove('open'); document.body.classList.remove('gal-lock'); img.src = ''; }

  document.addEventListener('click', function (e) {
    var a = e.target.closest('[data-gallery] a[href]');
    if (!a || e.metaKey || e.ctrlKey) return;
    e.preventDefault();
    var box = a.closest('[data-gallery]');
    var links = Array.prototype.slice.call(box.querySelectorAll('a[href]')).filter(function (x) { return !x.closest('[hidden]'); });
    items = links.map(function (x) { return x.href; });
    index = Math.max(0, links.indexOf(a));
    if (!overlay) build();
    overlay.classList.add('open');
    document.body.classList.add('gal-lock');
    show();
  });
})();
