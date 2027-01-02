// A browser alarm controls display only. It never starts a release.
(() => {
  const root = document.getElementById("intevia-maintenance");
  const bar = root.querySelector(".release-banner"), clock = root.querySelector("[data-time]");
  let alarm, poll, busy, generation = 0;
  // The same words as clock_words in core/event_hours.py. A browser that does not know the zone says UTC.
  function words(target, now) {
    const part = (moment, zone, options) => new Intl.DateTimeFormat("en-GB", {timeZone:zone, ...options}).format(new Date(moment * 1000));
    const day = {weekday:"long", day:"numeric", month:"long"};
    const say = zone => {
      const local = part(target, zone, day);
      const another = local !== part(target, "UTC", day) || local !== part(now, zone, day);
      return part(target, zone, {hour:"2-digit", minute:"2-digit", hourCycle:"h23"}) +
        (another ? " on " + local.replace(",", "") : "") + (zone === "UTC" ? " UTC" : " in " + zone.replaceAll("_", " "));
    };
    try { return say(root.dataset.zone || "UTC"); } catch { return say("UTC"); }
  }
  function resize() {
    document.documentElement.style.setProperty("--notice-space", bar.offsetHeight + 8 + "px");
  }
  if (window.ResizeObserver) new ResizeObserver(resize).observe(bar);
  function show(state) {
    clearTimeout(alarm);
    const {now, target, expiry} = state;
    const valid = Number.isFinite(now) && Number.isInteger(target) && target % 60 === 0 &&
      Number.isInteger(expiry) && target < expiry && expiry <= target + 360 && now < expiry;
    const visible = valid && now >= target - 900;
    if (visible) {
      const label = words(target, now);
      if (clock.textContent !== label) clock.textContent = label;
    }
    if (bar.hidden === visible) bar.hidden = !visible;
    resize();
    if (!valid) return;
    const start = performance.now();
    alarm = setTimeout(() => show({...state, now: now + (performance.now() - start) / 1000}),
                       Math.ceil(((visible ? expiry : target - 900) - now) * 1000));
  }
  async function refresh() {
    clearTimeout(poll);
    const version = ++generation;
    busy?.abort();
    const controller = busy = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 8000);
    poll = setTimeout(refresh, 60000);
    try {
      const response = await fetch("/_update-status", {credentials:"same-origin", cache:"no-store",
        mode:"same-origin", redirect:"error", referrerPolicy:"no-referrer", signal:controller.signal});
      if (version !== generation) return;
      if (response.status === 401 || response.status === 503) {
        show({});
        document.dispatchEvent(new CustomEvent("intevia:unavailable", {detail:response.status}));
      } else if (response.ok) {
        const status = await response.json();
        if (version === generation) {
          show(status);
          document.dispatchEvent(new Event("intevia:available"));
        }
      }
    } catch { /* Keep the existing expiry, even offline. */ }
    finally { clearTimeout(timeout); }
  }
  show({now:Number(root.dataset.now),target:Number(root.dataset.target),expiry:Number(root.dataset.until)});
  // HTML supplies the load sample. Stagger the first refresh across the minute.
  poll = setTimeout(refresh, 1 + Math.random() * 59000);
  window.addEventListener("online", refresh);
  document.addEventListener("resume", refresh);
  window.addEventListener("pageshow", e => { if (e.persisted) refresh(); });
  window.addEventListener("pagehide", () => {
    ++generation; busy?.abort(); clearTimeout(poll); show({});
  });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refresh();
  });
})();
