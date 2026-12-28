const fmt = d3.format(",");
const pct = d3.format(".1%");
const tip = d3.select("#tip");
const app = d3.select("#app");
const hourFmt = d3.timeFormat("%a %-I %p");
const toDate = h => new Date(h * 3600 * 1000);
const growthColor = g => g == null ? "#8C9AB8" : g >= 0.1 ? "#59D39A" : g <= -0.1 ? "#FF6B5B" : "#7FB2FF";
const signed = g => g == null ? "n/a" : (g > 0 ? "+" : "") + d3.format(".0%")(g);
const tzOffset = -new Date().getTimezoneOffset() / 60;
const localHour = u => ((u + tzOffset) % 24 + 24) % 24;
const hourLabel = h => d3.timeFormat("%-I %p")(new Date(2000, 0, 1, h));
let growthReady = false;
const nodeColor = c => growthReady ? growthColor(c.growth) : c.peak_hour == null ? "#8C9AB8" : d3.interpolateSinebow(localHour(c.peak_hour) / 24);

function showTip(ev, html) {
  tip.html(html).style("opacity", 1)
    .style("left", Math.min(ev.clientX + 14, innerWidth - 300) + "px").style("top", ev.clientY + 14 + "px");
}
const hideTip = () => tip.style("opacity", 0);

fetch("data.json", { cache: "no-store" }).then(r => { if (!r.ok) throw 0; return r.json(); })
  .then(render)
  .catch(() => app.html(`<div class="panel empty" style="margin-top:28px">No results yet.<br><br>
     Collect: <code>python -m bsky.collect --hours 24</code><br>then analyze: <code>python -m bsky.analyze</code></div>`));

function render(d) {
  const C = d.communities, T = d.totals, M = d.method;
  growthReady = !!M.growth_ready;
  d3.select("#title").text(growthReady ? "What Bluesky's communities are, and which ones grew"
    : "What Bluesky's communities are, and when each one is awake");
  const likesEst = Math.round(T.likes);
  const events = T.posts + likesEst + T.reposts;
  const start = d.window.start, end = d.window.end;

  app.append("section").attr("class", "kpis").html([
    [fmt(events), "events streamed"],
    [fmt(T.accounts_seen), "accounts seen"],
    [fmt(T.graph_accounts), "accounts in the graph"],
    [`${C.length} <span style="font-size:14px;color:#8C9AB8">of ${fmt(T.communities_found)}</span>`, `communities shown (${fmt(M.min_size)}+ accounts)`],
    [pct(T.covered), "of graph accounts covered"],
    [M.nmi_mean == null ? "n/a" : M.nmi_mean.toFixed(2), `stability across ${M.seeds} Leiden runs (NMI)`],
  ].map(([b, s]) => `<div class="kpi"><b>${b}</b><span>${s}</span></div>`).join(""));

  if (start != null)
    d3.select("#lede").append("span").html(` <br><br><b style="color:#E6ECF7">Window:</b> ${hourFmt(toDate(start))} to ${hourFmt(toDate(end + 1))} (your time), ${d.window.hours} full hours.`);

  const row = app.append("section").attr("class", "grid2");
  if (growthReady) growthChart(row.append("div").attr("class", "panel"), C);
  else rhythmChart(row.append("div").attr("class", "panel"), C);
  mapChart(row.append("div").attr("class", "panel"), C, d.links);

  const trend = app.append("section").attr("class", "panel");
  trend.append("h2").attr("id", "trendTitle");
  trend.append("p").attr("class", "note").text("Share of all active Bluesky accounts that were active in this community, hour by hour. Using a share rather than a count, removes the platform's own day and night rhythm. Click a card, a bar or a row to switch.");
  const trendSvg = trend.append("div");

  const cardsSec = app.append("section");
  cardsSec.append("h2").text("The communities");
  cardsSec.append("p").attr("class", "note").text(`Labels come from the terms each group uses most compared with Bluesky overall. A term is shown only if at least ${M.k_anon} accounts in the group used it.`);
  const cards = cardsSec.append("div").attr("class", "cards").selectAll(".card").data(C).join("div").attr("class", "card")
    .html(c => `<h3>${esc(c.label)}</h3>
      <div class="meta">${fmt(c.size)} accounts${c.growth != null ? ` · <span class="${c.growth > 0 ? "up" : c.growth < 0 ? "down" : ""}">${signed(c.growth)}</span> day over day` : ""}
      · busiest at ${c.peak_hour == null ? "n/a" : hourLabel(localHour(c.peak_hour))}${c.swing ? ` (${c.swing.toFixed(1)}× its quietest hour)` : ""}<br>
      ${pct(c.insularity)} of its interactions stay inside · stability ${c.stability.toFixed(2)}
      ${c.langs.length ? " · " + c.langs.filter(l => l.share >= 0.01).map(l => `${l.lang} ${d3.format(".0%")(l.share)}`).join(", ") : ""}</div>
      ${c.adult ? `<span class="chip w">terms hidden</span>` : ""}
      ${c.tags.map(t => `<span class="chip">#${esc(t.term)}</span>`).join("")}
      ${c.words.slice(0, 6).map(t => `<span class="chip w">${esc(t.term)}</span>`).join("")}`)
    .on("click", (_, c) => select(c));

  function select(c) {
    cards.classed("on", x => x === c);
    const extra = c.growth != null ? `${signed(c.growth)} day over day` : c.peak_hour != null ? `busiest at ${hourLabel(localHour(c.peak_hour))} your time` : "";
    d3.select("#trendTitle").html(`${esc(c.label)} <span style="color:#8C9AB8;font-weight:400;font-size:14px">· ${extra}</span>`);
    trendChart(trendSvg, c, C);
  }
  window.selectCommunity = select;
  const top = growthReady ? [...C].filter(c => c.growth != null).sort((a, b) => b.growth - a.growth)[0] : C[0];
  select(top);

  app.append("section").attr("class", "panel").html(`<h2>Method and limits</h2><ul class="method">
    <li><b>Graph:</b> one link per pair of accounts that interacted; like = 1, repost = 2, reply = 3. ${T.like_sample < 1 ? `A random ${d3.format(".0%")(T.like_sample)} of likes was kept to keep the database small; every repost and reply was kept.` : ""} Accounts with a single connection are dropped (2-core), since they can't belong to a group.</li>
    <li><b>Communities:</b> Leiden (modularity, resolution ${M.resolution}). Re-run with ${M.seeds - 1} other seeds; each card's stability is the overlap with its closest match in those runs (1 = identical).</li>
    <li><b>Rhythm and growth:</b> each hour, a community's share of all active accounts. Its busiest hour shows where in the world it lives. Growth compares each clock hour with the same clock hour a day later, so a time-zone rhythm can't pass for growth; ${growthReady ? "this window is long enough for that." : "it needs 36+ hours of data, and this window is one day, so no growth is claimed."}</li>
    <li><b>Privacy:</b> account IDs are hashed with a secret salt that stays on the collecting machine; posts are used only to count terms; nothing below the community level leaves it.</li></ul>`);
}

function growthChart(el, C) {
  el.append("h2").text("Rising and falling");
  el.append("p").attr("class", "note").text("Change in each community's share of active accounts, first third of the window vs last third.");
  const rows = C.filter(c => c.growth != null).sort((a, b) => b.growth - a.growth);
  if (!rows.length) return el.append("p").attr("class", "note").text("Needs at least 6 full hours of data.");
  const W = 560, rowH = 24, m = { t: 6, r: 50, b: 24, l: 210 }, H = m.t + m.b + rows.length * rowH;
  const svg = el.append("svg").attr("viewBox", `0 0 ${W} ${H}`).attr("width", "100%");
  const ext = d3.max(rows, r => Math.abs(r.growth)) || 1;
  const x = d3.scaleLinear([-ext, ext], [m.l, W - m.r]).nice();
  const y = d3.scaleBand(rows.map(r => r.id), [m.t, H - m.b]).padding(0.25);
  svg.append("g").attr("class", "axis").attr("transform", `translate(0,${H - m.b})`).call(d3.axisBottom(x).ticks(5).tickFormat(d3.format("+.0%")));
  svg.append("line").attr("x1", x(0)).attr("x2", x(0)).attr("y1", m.t).attr("y2", H - m.b).attr("stroke", "#3A4A70");
  const g = svg.selectAll(".r").data(rows).join("g").style("cursor", "pointer").on("click", (_, c) => window.selectCommunity(c));
  g.append("rect").attr("x", r => Math.min(x(0), x(r.growth))).attr("width", r => Math.abs(x(r.growth) - x(0)))
    .attr("y", r => y(r.id)).attr("height", y.bandwidth()).attr("rx", 3).attr("fill", r => growthColor(r.growth))
    .on("mousemove", (ev, r) => showTip(ev, `<b>${esc(r.label)}</b><br>${signed(r.growth)} share change<br>${fmt(r.size)} accounts`)).on("mouseleave", hideTip);
  g.append("text").attr("x", m.l - 8).attr("y", r => y(r.id) + y.bandwidth() / 2).attr("dy", "0.35em").attr("text-anchor", "end")
    .text(r => trim(r.label, 30)).style("fill", "#E6ECF7");
  g.append("text").attr("x", r => r.growth >= 0 ? x(r.growth) + 5 : x(r.growth) - 5).attr("text-anchor", r => r.growth >= 0 ? "start" : "end")
    .attr("y", r => y(r.id) + y.bandwidth() / 2).attr("dy", "0.35em").text(r => signed(r.growth));
}

function rhythmChart(el, C) {
  el.append("h2").text("When each community is awake");
  el.append("p").attr("class", "note").text("Each row is one community; each column an hour of the day in your time. Brighter = a bigger share of everyone active on Bluesky at that hour, relative to the community's own busiest hour.");
  const rows = C.filter(c => c.peak_hour != null).sort((a, b) => localHour(a.peak_hour) - localHour(b.peak_hour));
  const W = 560, rowH = 20, m = { t: 6, r: 8, b: 26, l: 210 }, H = m.t + m.b + rows.length * rowH;
  const svg = el.append("svg").attr("viewBox", `0 0 ${W} ${H}`).attr("width", "100%");
  const x = d3.scaleBand(d3.range(24), [m.l, W - m.r]).padding(0.06);
  const y = d3.scaleBand(rows.map(r => r.id), [m.t, H - m.b]).padding(0.1);
  const color = d3.interpolateRgb("#0C1428", "#7FB2FF");
  svg.append("g").attr("class", "axis").attr("transform", `translate(0,${H - m.b})`)
    .call(d3.axisBottom(x).tickValues([0, 6, 12, 18]).tickFormat(hourLabel).tickSize(0)).select(".domain").remove();
  const g = svg.selectAll(".row").data(rows).join("g").style("cursor", "pointer").on("click", (_, c) => window.selectCommunity(c));
  g.append("text").attr("x", m.l - 8).attr("y", r => y(r.id) + y.bandwidth() / 2).attr("dy", "0.35em").attr("text-anchor", "end")
    .text(r => trim(r.label, 30)).style("fill", "#E6ECF7");
  g.each(function (r) {
    const max = d3.max(r.clock) || 1;
    d3.select(this).selectAll("rect").data(r.clock.map((v, u) => ({ v, h: localHour(u) }))).join("rect")
      .attr("x", p => x(p.h)).attr("y", y(r.id)).attr("width", x.bandwidth()).attr("height", y.bandwidth()).attr("rx", 2)
      .attr("fill", p => p.v == null ? "#0A1122" : color(p.v / max))
      .on("mousemove", (ev, p) => showTip(ev, `<b>${esc(r.label)}</b><br>${hourLabel(p.h)}: ${p.v == null ? "no data" : d3.format(".2%")(p.v) + " of active accounts"}`))
      .on("mouseleave", hideTip);
  });
}

function mapChart(el, C, links) {
  el.append("h2").text("How the communities connect");
  el.append("p").attr("class", "note").text(`Circle size = accounts; line width = interactions between two groups; colour = ${growthReady ? "growth" : "busiest hour (your time)"}. Drag to rearrange.`);
  const W = 480, H = 440;
  const svg = el.append("svg").attr("viewBox", `0 0 ${W} ${H}`).attr("width", "100%");
  const nodes = C.map(c => ({ ...c }));
  const byId = new Map(nodes.map(n => [n.id, n]));
  const maxN = d3.max(links, l => l.n) || 1;
  const L = links.filter(l => l.n >= maxN * 0.02).map(l => ({ source: byId.get(l.a), target: byId.get(l.b), n: l.n }));
  const r = d3.scaleSqrt([0, d3.max(nodes, n => n.size)], [0, 46]);
  const w = d3.scaleLinear([0, maxN], [0.4, 9]);
  const link = svg.append("g").selectAll("line").data(L).join("line").attr("stroke", "#4C8DFF").attr("stroke-opacity", 0.35).attr("stroke-width", l => w(l.n));
  const node = svg.append("g").selectAll("g").data(nodes).join("g").style("cursor", "pointer")
    .on("click", (_, n) => window.selectCommunity(C.find(c => c.id === n.id)))
    .on("mousemove", (ev, n) => showTip(ev, `<b>${esc(n.label)}</b><br>${fmt(n.size)} accounts · ${signed(n.growth)}<br>${pct(n.insularity)} of interactions inside`))
    .on("mouseleave", hideTip)
    .call(d3.drag().on("start", (ev, n) => { if (!ev.active) sim.alphaTarget(0.3).restart(); n.fx = n.x; n.fy = n.y; })
      .on("drag", (ev, n) => { n.fx = ev.x; n.fy = ev.y; }).on("end", (ev, n) => { if (!ev.active) sim.alphaTarget(0); n.fx = n.fy = null; }));
  node.append("circle").attr("r", n => Math.max(4, r(n.size))).attr("fill", nodeColor).attr("fill-opacity", 0.8).attr("stroke", "#060B18").attr("stroke-width", 1.5);
  node.append("text").attr("text-anchor", "middle").attr("dy", n => Math.max(4, r(n.size)) + 13).text(n => trim(n.label.split(" · ")[0], 18)).style("fill", "#E6ECF7").style("font-size", "11px");
  const sim = d3.forceSimulation(nodes)
    .force("link", d3.forceLink(L).distance(110).strength(l => 0.1 + 0.6 * l.n / maxN))
    .force("charge", d3.forceManyBody().strength(-260))
    .force("center", d3.forceCenter(W / 2, H / 2))
    .force("collide", d3.forceCollide(n => Math.max(4, r(n.size)) + 14))
    .on("tick", () => {
      nodes.forEach(n => { const rr = Math.max(4, r(n.size)) + 4; n.x = Math.max(rr + 34, Math.min(W - rr - 34, n.x)); n.y = Math.max(rr, Math.min(H - rr - 14, n.y)); });
      link.attr("x1", l => l.source.x).attr("y1", l => l.source.y).attr("x2", l => l.target.x).attr("y2", l => l.target.y);
      node.attr("transform", n => `translate(${n.x},${n.y})`);
    });
}

function trendChart(el, c, C) {
  el.selectAll("*").remove();
  const W = 1100, H = 300, m = { t: 14, r: 20, b: 30, l: 56 };
  const svg = el.append("svg").attr("viewBox", `0 0 ${W} ${H}`).attr("width", "100%");
  const pts = c.hourly.map(p => ({ t: toDate(p.h), share: p.share, active: p.active }));
  if (!pts.length) return;
  const x = d3.scaleTime(d3.extent(pts, p => p.t), [m.l, W - m.r]);
  const y = d3.scaleLinear([0, d3.max(pts, p => p.share) * 1.15 || 1], [H - m.b, m.t]).nice();
  svg.append("g").attr("class", "axis").attr("transform", `translate(0,${H - m.b})`).call(d3.axisBottom(x).ticks(8).tickFormat(d3.timeFormat("%-I %p")));
  svg.append("g").attr("class", "axis").attr("transform", `translate(${m.l},0)`).call(d3.axisLeft(y).ticks(5).tickFormat(d3.format(".2%")));
  const third = Math.floor(pts.length / 3);
  if (third && growthReady) [[0, third - 1], [pts.length - third, pts.length - 1]].forEach(([a, b]) =>
    svg.append("rect").attr("x", x(pts[a].t)).attr("width", Math.max(2, x(pts[b].t) - x(pts[a].t))).attr("y", m.t).attr("height", H - m.b - m.t).attr("fill", "#4C8DFF").attr("opacity", 0.06));
  const col = growthReady ? growthColor(c.growth) : "#7FB2FF";
  svg.append("path").datum(pts).attr("fill", col).attr("opacity", 0.12).attr("d", d3.area().x(p => x(p.t)).y0(H - m.b).y1(p => y(p.share)).curve(d3.curveMonotoneX));
  svg.append("path").datum(pts).attr("fill", "none").attr("stroke", col).attr("stroke-width", 2.4).attr("d", d3.line().x(p => x(p.t)).y(p => y(p.share)).curve(d3.curveMonotoneX));
  svg.selectAll("circle").data(pts).join("circle").attr("cx", p => x(p.t)).attr("cy", p => y(p.share)).attr("r", 3.2).attr("fill", col)
    .on("mousemove", (ev, p) => showTip(ev, `${hourFmt(p.t)}<br><b>${d3.format(".2%")(p.share)}</b> of active accounts<br>${fmt(p.active)} community accounts active`)).on("mouseleave", hideTip);
}

function trim(s, n) { return s.length > n ? s.slice(0, n - 1) + "…" : s; }
function esc(s) { return String(s).replace(/[&<>"']/g, ch => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch])); }
