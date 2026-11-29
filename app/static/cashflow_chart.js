/*
 * Monthly cash-flow chart (Rentals): one bar per month for net cash flow
 * (green above zero, red below) and a line for the running total since the
 * first month. Hover a month to see income, expenses, net and running total.
 *
 *   drawCashflowChart(container, rows)
 *   rows = [{month: "2026-03", income: 1200, expenses: 1500, net: -300}, ...] oldest first
 */
(function () {
  var NS = 'http://www.w3.org/2000/svg';
  var MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

  function el(tag, attrs, parent) {
    var n = document.createElementNS(NS, tag);
    for (var k in attrs) n.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(n);
    return n;
  }
  function money(v) {
    var s = '$' + Math.round(Math.abs(v)).toLocaleString('en-US');
    return v < 0 ? '−' + s : s;
  }
  function short(v) {
    var a = Math.abs(v), s;
    if (a >= 1000000) s = (a / 1000000).toFixed(a >= 10000000 ? 0 : 1) + 'M';
    else if (a >= 1000) s = (a / 1000).toFixed(a >= 10000 ? 0 : 1) + 'k';
    else s = Math.round(a);
    return (v < 0 ? '−$' : '$') + String(s).replace('.0', '');
  }
  function monthName(key, withYear) {
    var p = key.split('-');
    return MONTHS[+p[1] - 1] + (withYear ? " '" + p[0].slice(2) : '');
  }
  function niceStep(range) {
    var raw = range / 4, mag = Math.pow(10, Math.floor(Math.log10(raw || 1))), r = raw / mag;
    return (r <= 1 ? 1 : r <= 2 ? 2 : r <= 2.5 ? 2.5 : r <= 5 ? 5 : 10) * mag;
  }

  window.drawCashflowChart = function (container, rows) {
    container.innerHTML = '';
    if (!rows || !rows.length) {
      container.innerHTML = '<p class="muted" style="text-align:center; padding:24px 0; margin:0;">No months recorded yet.</p>';
      return;
    }
    var running = 0;
    var data = rows.map(function (r) { running += r.net; return {month: r.month, income: r.income, expenses: r.expenses, net: r.net, total: running}; });

    var W = Math.max(container.clientWidth || 600, 320), H = 260;
    var padL = 58, padR = 14, padT = 14, padB = 34;
    var vals = [0];
    data.forEach(function (d) { vals.push(d.net, d.total); });
    var lo = Math.min.apply(null, vals), hi = Math.max.apply(null, vals);
    if (hi === lo) { hi += 100; lo -= 100; }
    var step = niceStep(hi - lo);
    lo = Math.floor(lo / step) * step; hi = Math.ceil(hi / step) * step;
    var plotW = W - padL - padR, plotH = H - padT - padB;
    function y(v) { return padT + (hi - v) / (hi - lo) * plotH; }
    var slot = plotW / data.length, barW = Math.max(4, Math.min(38, slot * 0.6));
    function cx(i) { return padL + slot * (i + 0.5); }

    var svg = el('svg', {viewBox: '0 0 ' + W + ' ' + H, width: '100%', height: H, role: 'img',
      'aria-label': 'Monthly net cash flow and running total', 'class': 'cf-svg'}, container);

    // Grid and y labels.
    for (var v = lo; v <= hi + step / 2; v += step) {
      el('line', {x1: padL, x2: W - padR, y1: y(v), y2: y(v), 'class': v === 0 ? 'cf-zero' : 'cf-grid'}, svg);
      var t = el('text', {x: padL - 8, y: y(v) + 4, 'text-anchor': 'end', 'class': 'cf-axis'}, svg);
      t.textContent = short(v);
    }
    // Bars.
    data.forEach(function (d, i) {
      var top = y(Math.max(d.net, 0)), bottom = y(Math.min(d.net, 0));
      el('rect', {x: cx(i) - barW / 2, y: top, width: barW, height: Math.max(1, bottom - top), rx: 3,
        'class': d.net >= 0 ? 'cf-bar-up' : 'cf-bar-down'}, svg);
    });
    // Running total line.
    var path = data.map(function (d, i) { return (i ? 'L' : 'M') + cx(i).toFixed(1) + ' ' + y(d.total).toFixed(1); }).join(' ');
    el('path', {d: path, 'class': 'cf-line'}, svg);
    data.forEach(function (d, i) { el('circle', {cx: cx(i), cy: y(d.total), r: 3.5, 'class': 'cf-dot'}, svg); });
    // X labels: thin them out when there are many months; show the year on January and the first month.
    var every = Math.ceil(data.length / Math.max(1, Math.floor(plotW / 52)));
    data.forEach(function (d, i) {
      if (i % every && i !== data.length - 1) return;
      var tx = el('text', {x: cx(i), y: H - padB + 18, 'text-anchor': 'middle', 'class': 'cf-axis'}, svg);
      tx.textContent = monthName(d.month, i === 0 || d.month.slice(5) === '01');
    });

    // Hover: a highlight column and a tooltip.
    var hl = el('rect', {y: padT, height: plotH, width: slot, 'class': 'cf-hover', visibility: 'hidden'}, svg);
    var tip = document.createElement('div');
    tip.className = 'cf-tip'; tip.hidden = true;
    container.style.position = 'relative';
    container.appendChild(tip);
    data.forEach(function (d, i) {
      var hit = el('rect', {x: padL + slot * i, y: padT, width: slot, height: plotH, fill: 'transparent'}, svg);
      hit.addEventListener('mouseenter', function () {
        hl.setAttribute('x', padL + slot * i); hl.setAttribute('visibility', 'visible');
        tip.innerHTML = '<strong>' + monthName(d.month, true).replace("'", '20') + '</strong>' +
          '<div><span>Income</span><span>' + money(d.income) + '</span></div>' +
          '<div><span>Expenses</span><span>' + money(-d.expenses) + '</span></div>' +
          '<div class="' + (d.net >= 0 ? 'profit-up' : 'profit-down') + '"><span>Net</span><span>' + money(d.net) + '</span></div>' +
          '<div class="cf-tip-total"><span>Running total</span><span>' + money(d.total) + '</span></div>';
        tip.hidden = false;
        var scale = container.clientWidth / W, left = cx(i) * scale + 14;
        if (left + tip.offsetWidth > container.clientWidth) left = cx(i) * scale - tip.offsetWidth - 14;
        tip.style.left = Math.max(0, left) + 'px';
        tip.style.top = '8px';
      });
      hit.addEventListener('mouseleave', function () { hl.setAttribute('visibility', 'hidden'); tip.hidden = true; });
    });

    var legend = document.createElement('div');
    legend.className = 'cf-legend';
    legend.innerHTML = '<span><i class="cf-key-up"></i>Net cash flow (month)</span><span><i class="cf-key-down"></i>Negative month</span><span><i class="cf-key-line"></i>Running total</span>';
    container.appendChild(legend);
  };
})();
