const el = id => document.getElementById(id);
const samples = {
  Maya: "Our AC is blowing warm air. Could someone come tomorrow?",
  Omar: "Can someone clean the AC filters in our flat tomorrow?",
  Leila: "We need to install a new split AC in the bedroom.",
  Ravi: "Hi, what do you charge?",
  Sara: "My AC is dripping water. Can you send a technician?",
  Noor: "Please stop contacting me about AC repair."
};
let space = localStorage.getItem("coolline") || crypto.randomUUID();
localStorage.setItem("coolline", space);
let selected, state, working = false;
const endpoint = () => `/api/${space}`;
const clock = slot => slot.slice(11, 16);

function add(parent, tag, text, style = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = style;
  parent.append(node);
  return node;
}

function notify(text, style = "") {
  el("notice").textContent = text;
  el("notice").className = style;
}

async function api(path = "", body) {
  const response = await fetch(endpoint() + path, body ? {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)
  } : {});
  if (!response.ok) {
    const error = await response.json();
    throw new Error(typeof error.detail === "string" ? error.detail : "Check the inquiry and try again.");
  }
  return response.json();
}

async function run(action) {
  if (working) return;
  working = true;
  document.querySelectorAll("button, input, textarea, select").forEach(node => node.disabled = true);
  try {
    await action();
  } catch (error) {
    notify(error.message, "error");
    try { state = await api(); } catch { state = null; }
  } finally {
    working = false;
    document.querySelectorAll("button, input, textarea, select").forEach(node => node.disabled = false);
    el("add").disabled = !state;
    if (state) render();
    else {
      el("actions").replaceChildren();
      notify("Desk unavailable. Refresh before trying again.", "error");
    }
  }
}

function schedule() {
  const date = new Date(state.slots[0]);
  el("day").textContent = date.toLocaleDateString("en-GB", {
    weekday: "long", day: "numeric", month: "short", timeZone: "Asia/Dubai"
  }) + " · Dubai time · 1 hour per visit";
  const grid = el("slots");
  grid.replaceChildren();
  for (const slot of state.slots) {
    const booking = state.bookings.find(b => b.slot === slot);
    const blocked = state.remote.includes(slot);
    const held = booking?.status === "pending";
    const card = add(grid, "div", "", "time " + (held ? "held" : booking || blocked ? "booked" : ""));
    add(card, "strong", clock(slot));
    add(card, "span", held ? "On hold" : booking?.person || (blocked ? "Busy" : state.available ? "Open" : "Unknown"));
  }
  if (!state.available) notify("Calendar unavailable. Refresh to check availability.", "error");
}

function detail(lead) {
  const info = el("detail"), actions = el("actions"), emails = el("emails");
  for (const node of [info,actions,emails]) node.replaceChildren();
  if (!lead) {
    add(info,"h2","Ready for the first inquiry");
    add(info,"p","Qualify Maya’s request, choose a time, then try the same time for Omar. Only one appointment can be confirmed.");
    const demo = add(actions,"button","Prepare last-slot demo");
    demo.onclick = () => run(async () => {
      notify("Booking two sample visits…");
      for (const [i,person] of ["Leila","Sara"].entries()) {
        await api("/inquiries", {person, message:samples[person], area:"Dubai", consent:true});
        state = {...state,...await api("/appointments",{person,slot:state.slots[i]})};
      }
      selected = "Sara";
      notify("Two sample visits booked. Qualify Maya and Omar to compete for the final slot.", "ok");
    });
    return;
  }
  const title = add(info, "div", "", "line");
  add(title, "h2", `${lead.person} · ${lead.service}`);
  add(title, "span", lead.engine, "badge");
  add(info, "p", `“${lead.message}”`);
  add(info, "strong", lead.reason);
  const reservation = state.bookings.find(b => b.person === selected);
  if (reservation?.status === "confirmed") {
    const link = add(actions, "a", `Confirmed · ${reservation.slot.slice(0,10)} ${clock(reservation.slot)} · Download .ics`);
    link.href = endpoint() + `/calendar/${selected}.ics`;
    add(info, "p", `${reservation.connected ? "CalDAV verified" : "Local event"} · ${reservation.uid.slice(0,10)}`, "hint");
  } else if (reservation) {
    const retry = add(actions,"button",`Verify held visit · ${clock(reservation.slot)}`);
    retry.onclick = () => book(reservation.slot);
  } else if (lead.stage === "qualified" && state.available) {
    for (const slot of state.slots) {
      const taken = state.bookings.some(b => b.slot === slot) || state.remote.includes(slot);
      const button = add(actions, "button", (taken ? "Try taken " : "Book ") + clock(slot), taken ? "taken" : "");
      button.onclick = () => book(slot);
      button.disabled = state.remote.includes(slot);
    }
  }
  const mail = state.mail.filter(m => m.person === selected);
  if (mail.length) add(emails, "h3", `Follow-up history · ${mail.length}`);
  mail.forEach((item,i) => {
    const entry = add(emails,"details","");
    entry.open = i === 0;
    add(entry,"summary",`${item.subject} · ${item.status}`);
    add(entry,"p",`To: ${item.person.toLowerCase()}@example.test · ${clock(item.created)}`, "hint");
    add(entry,"p",item.body);
  });
}

function render() {
  el("mode").textContent = state.connected ? "CalDAV + Mailpit · Test mode" : "Local calendar · Email preview";
  el("count").textContent = state.leads.length;
  const picker = el("person"), queue = el("people");
  const remaining = Object.keys(samples).filter(name => !state.leads.some(l => l.person === name));
  if ([...picker.options].map(o=>o.value).join() !== remaining.join()) {
    const current = picker.value;
    picker.replaceChildren();
    remaining.forEach(name => add(picker,"option",name));
    if (remaining.includes(current)) picker.value = current;
    else picker.onchange();
  }
  el("add").disabled = !remaining.length;
  el("add").textContent = remaining.length ? "Qualify & follow up →" : "Desk full · Start a new desk";
  el("ai").disabled = !state.ai;
  el("aiLabel").textContent = state.ai ? "Classify with Groq" : "Local rules · AI not configured";
  queue.replaceChildren();
  if (!state.leads.length) add(queue,"p","No inquiries yet.");
  if (!state.leads.some(l => l.person === selected)) selected = state.leads[0]?.person;
  for (const lead of state.leads) {
    const row = add(queue,"button",lead.person,"person" + (lead.person === selected ? " active" : ""));
    add(row,"span",lead.stage,"badge " + lead.stage);
    row.onclick = () => { selected = lead.person; render(); };
  }
  schedule();
  detail(state.leads.find(l => l.person === selected));
}

function book(slot) {
  run(async () => {
    notify("Checking the reservation…");
    state = {...state,...await api("/appointments",{person:selected,slot})};
    notify(`${selected} confirmed for ${clock(slot)} Dubai time.`, "ok");
  });
}

el("person").onchange = () => {
  el("message").value = samples[el("person").value] || "";
  el("area").selectedIndex = 0;
  el("consent").checked = el("consent").defaultChecked;
};
el("intake").onsubmit = event => {
  event.preventDefault();
  run(async () => {
    const person = el("person").value;
    notify("Checking the inquiry…");
    state = {...state,...await api("/inquiries",{person,message:el("message").value,area:el("area").value,
      ai:el("ai").checked,consent:el("consent").checked})};
    selected = person;
    notify(`${person} · ${state.leads.find(l => l.person === person).reason}`, "ok");
  });
};
el("refresh").onclick = () => run(async () => { state = await api(); notify("Desk updated.", "ok"); });
el("reset").onclick = () => { localStorage.removeItem("coolline"); location.reload(); };
run(async () => { state = await api(); el("ai").checked = state.ai; });
