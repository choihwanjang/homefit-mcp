"use strict";

const $ = (id) => document.getElementById(id);
const form = $("search-form");
const results = $("result-content");
const statusBox = $("search-state");
let searching = false;
let timer = null;

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function money(value) {
  const amount = Number(value);
  if (!Number.isFinite(amount)) return "미확인";
  if (amount >= 10000) {
    const whole = Math.floor(amount / 10000);
    const rest = Math.round((amount % 10000) * 100) / 100;
    return `${whole.toLocaleString("ko-KR")}억${rest ? ` ${rest.toLocaleString("ko-KR")}만원` : "원"}`;
  }
  return `${amount.toLocaleString("ko-KR")}만원`;
}

function minutes(value) {
  return Number.isFinite(Number(value)) ? Number(value).toLocaleString("ko-KR", { maximumFractionDigits: 1 }) : "미확인";
}

function mode() { return form.querySelector('input[name="mode"]:checked').value; }
function deal() { return form.querySelector('input[name="deal"]:checked').value; }

function updateControls() {
  const single = mode() === "single";
  $("workplace2").hidden = single;
  ["work2", "limit2", "arrival2"].forEach((id) => { $(id).disabled = single; });
  $("rent-field").hidden = deal() !== "월세";
  $("rent").required = deal() === "월세";
  $("rent").disabled = deal() !== "월세";
  $("kids-field").hidden = !$("kids").checked;
  $("priority").options[0].text = single ? "직장까지의 통근이 짧게" : "두 사람 모두 짧은 통근";
  Array.from($("priority").options).forEach((option) => {
    option.disabled = single && option.value !== "both";
  });
  if (single && $("priority").value !== "both") $("priority").value = "both";
  $("deposit-human").textContent = money($("deposit").value);
}

function preset(name, notify = true) {
  if (searching) return;
  const single = name === "single";
  form.querySelector(`input[name="mode"][value="${single ? "single" : "couple"}"]`).checked = true;
  form.querySelector(`input[name="deal"][value="${single ? "월세" : "전세"}"]`).checked = true;
  $("work1").value = single ? "강남역" : "판교역";
  $("work2").value = single ? "" : "여의도역";
  $("limit1").value = single ? 45 : 50;
  $("limit2").value = 50;
  $("arrival1").value = "08:30";
  $("arrival2").value = "08:30";
  $("deposit").value = single ? 2000 : 40000;
  $("rent").value = 60;
  $("area-min").value = single ? 15 : 55;
  $("area-max").value = single ? 35 : 62;
  form.querySelectorAll('input[name="house-type"]').forEach((input) => {
    input.checked = input.value === (single ? "오피스텔" : "아파트");
  });
  $("regions").value = single ? "서울 관악구" : "서울 관악구 봉천동";
  $("priority").value = "both";
  $("kids").checked = !single;
  $("kids-age").value = "초등";
  $("arrival-date").value = "";
  $("form-error").hidden = true;
  updateControls();
  if (notify) {
    statusBox.replaceChildren(element("span", "", `${single ? "1인가구 월세" : "판교·여의도 전세"} 예시를 입력했어요. 조건을 확인하고 검색해 주세요.`));
    statusBox.hidden = false;
    $("work1").focus({ preventScroll: true });
    $("search-form").scrollIntoView({ behavior: "smooth", block: "start" });
  }
}

function collectConditions() {
  const workplace = (i) => ({ label: `직장 ${i}`, query: $(`work${i}`).value.trim(),
    arrive_by: $(`arrival${i}`).value, max_min: Number($(`limit${i}`).value) });
  const houseTypes = Array.from(form.querySelectorAll('input[name="house-type"]:checked')).map((input) => input.value);
  if (!houseTypes.length) throw new Error("집의 형태를 하나 이상 선택해 주세요.");
  const minArea = Number($("area-min").value);
  const maxArea = Number($("area-max").value);
  if (minArea > maxArea) throw new Error("최대 면적은 최소 면적 이상이어야 해요.");
  const workplaces = [workplace(1)];
  if (mode() === "couple") workplaces.push(workplace(2));
  if (workplaces.some((w) => w.query.length < 2)) throw new Error("직장 주소 또는 역 이름을 두 글자 이상 입력해 주세요.");
  const regions = $("regions").value.split(/[\n,]+/).map((v) => v.trim()).filter(Boolean);
  if (regions.length > 12) throw new Error("탐색 지역은 최대 12개까지 입력할 수 있어요.");
  const conditions = { workplaces, deal: deal(), deposit_max_man: Number($("deposit").value),
    rent_max_man: deal() === "월세" ? Number($("rent").value) : null,
    area_m2: [minArea, maxArea], house_types: houseTypes, priority: $("priority").value,
    family: $("kids").checked ? { kids: $("kids-age").value } : null, top_k: 5 };
  if (regions.length) conditions.region_queries = regions;
  if ($("arrival-date").value) conditions.arrival_date = $("arrival-date").value;
  return conditions;
}

async function connections() {
  try {
    const response = await fetch("/api/ui/status", { cache: "no-store" });
    if (!response.ok) throw new Error("status");
    const info = await response.json();
    const names = { kakao_local: "카카오", google_routes: "Google", public_data: "공공데이터" };
    const badges = $("connection-badges");
    badges.replaceChildren();
    Object.entries(names).forEach(([key, label]) => {
      const ok = Boolean(info.keys_configured[key]);
      badges.append(element("span", `connection-badge${ok ? "" : " missing"}`, `${label} ${ok ? "설정됨" : "키 필요"}`));
    });
    $("connection-message").textContent = Object.values(info.keys_configured).every(Boolean)
      ? "조회할 준비가 됐어요 · API 키 설정 확인" : "서버의 .env 설정을 확인해 주세요";
  } catch (_) {
    $("connection-message").textContent = "서버 연결을 확인할 수 없어요";
  }
}

function safeLink(label, href) {
  try {
    const url = new URL(href);
    if (!["https:", "http:"].includes(url.protocol)) return element("span", "", "링크 미확인");
    const link = element("a", "", label);
    link.href = url.href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    return link;
  } catch (_) { return element("span", "", "링크 미확인"); }
}

function smallMetric(parent, label, value) {
  const node = element("span", "");
  node.append(document.createTextNode(`${label} `), element("strong", "", value));
  parent.append(node);
}

function renderCard(item, conditions) {
  const card = element("article", `result-card${item.rank === 1 ? " best" : ""}`);
  const top = element("div", "card-top");
  const title = element("div", "");
  const titleRow = element("div", "card-title-row");
  titleRow.append(element("span", "rank", item.rank), element("h3", "", item.name));
  title.append(titleRow, element("p", "card-address", item.address + (item.build_year ? ` · ${item.build_year}년 준공` : "")));
  top.append(title, element("span", "type-tag", item.house_type));
  const main = element("div", "card-main");
  const commute = element("div", "");
  commute.append(element("div", "metric-label", "출근 도착 시각 기준 예상 통근"));
  const people = element("div", "commute-row");
  Object.entries(item.commute).forEach(([name, duration]) => {
    const person = element("div", "commute-person");
    person.append(element("span", "person-name", name), element("strong", "", minutes(duration)), element("span", "minutes", "분"));
    people.append(person);
  });
  commute.append(people);
  const price = element("div", "");
  price.append(element("div", "metric-label", `최근 신규 ${item.price.deal} 계약 중앙값`), element("div", "price-value", money(item.price.median_man)));
  price.append(element("p", "price-detail", `신규 ${item.price.new_deals}건 · 예산 이내 계약 ${item.price.budget_matching_deals}건`));
  if (item.price.deal === "월세") {
    price.append(element("p", "price-detail", `예산 내 계약 보증금 중앙값 ${money(item.price.matching_deposit_median_man)} · 관리비 제외`));
  }
  main.append(commute, price);
  const life = element("div", "life-metrics");
  const data = item.life || {};
  [["convenience_500m", "편의점 500m"], ["daycare_500m", "어린이집·유치원 500m"]].forEach(([key, label]) => {
    if (data[key]) smallMetric(life, label, data[key].status === "verified" ? `${data[key].count}곳` : "미확인");
  });
  if (data.nearest_station && data.nearest_station.nearest) {
    const station = data.nearest_station.nearest;
    smallMetric(life, station.name, `직선 ${station.straight_distance_m}m`);
  }
  const around = (found) => {
    if (!found || found.status !== "verified" || found.count_far === undefined) return "미확인";
    if (!found.count_far) return "2km 안 없음";
    if (found.count_near === 0) return `1km 없음 · 가장 가까운 ${(found.nearest_m / 1000).toFixed(1)}km · 2km ${found.count_far}곳`;
    return `1km ${found.count_near ?? `${found.count_near_min}+`}곳 · 2km ${found.count_far}곳`;
  };
  if (data.mart) smallMetric(life, "마트", around(data.mart));
  if (data.pediatrics_map) smallMetric(life, "소아청소년과", around(data.pediatrics_map));
  if (data.elementary && data.elementary.name) smallMetric(life, "인근 초등학교", data.elementary.name);
  if (!life.childNodes.length) smallMetric(life, "생활 인프라", "확인 정보 없음");
  const bottom = element("div", "card-bottom");
  const details = element("details", "");
  details.append(element("summary", "", "계약·통근 근거 보기"));
  const evidence = element("div", "evidence");
  evidence.append(element("p", "", `계약 가격 범위 ${money(item.price.min_man)} ~ ${money(item.price.max_man)}. 면적·거래유형이 같은 신규 계약 기준이며 관리비는 제외됩니다.`));
  const period = (item.price.months || []).map((v) => `${v.slice(0, 4)}.${v.slice(4)}`).join(" / ");
  evidence.append(element("p", "", `계약 조회 월: ${period}`));
  evidence.append(element("p", "", item.price.basis));
  Object.entries(item.commute_evidence || {}).forEach(([name, route]) => {
    const limit = conditions.workplaces.find((w) => w.label === name);
    evidence.append(element("p", "", `${name}: ${route.arrival_time || "지정 시각"} 도착 · ${minutes(route.minutes)}분${limit ? ` / 상한 ${limit.max_min}분` : ""} · Google Maps`));
  });
  if (data.pediatrics) {
    const p = data.pediatrics;
    evidence.append(element("p", "", p.status === "verified"
      ? `소아과 정규 진료시간: 평일 야간 ${p.late_weekday === null ? "미확인" : `${p.late_weekday}곳`}, 토요일 ${p.sat === null ? "미확인" : `${p.sat}곳`}, 일요일 ${p.sun === null ? "미확인" : `${p.sun}곳`}. 진료시간 미제공 ${p.hours_unknown ?? "미확인"}곳. 당일 운영은 별도 확인이 필요합니다.`
      : "소아과 진료시간은 미확인입니다."));
  }
  if (data.elementary && data.elementary.walk_min_estimate !== undefined) {
    evidence.append(element("p", "", `${data.elementary.name}: 직선거리 기반 약 ${data.elementary.walk_min_estimate}분 추정. 실제 보행경로·배정 학교가 아닙니다.`));
  }
  if (item.price.retrieved_at) evidence.append(element("p", "", `실거래 자료 조회: ${new Date(item.price.retrieved_at).toLocaleString("ko-KR", { timeZone: "Asia/Seoul" })}`));
  evidence.append(safeLink("실거래 데이터 출처", item.price.source_url));
  details.append(evidence);
  const links = element("div", "card-links");
  links.append(safeLink("Google Maps", item.links.google_map), safeLink("네이버 부동산 지도", item.links.naver_land_map));
  bottom.append(details, links);
  card.append(top, main, life, bottom);
  return card;
}

function renderError(error) {
  const box = element("div", "notice error-notice");
  box.append(element("h3", "", "조건을 확인하고 다시 시도해 주세요"), element("p", "", error.message || "검색을 완료하지 못했어요."));
  if (error.fields && error.fields.length) {
    const list = element("ul", "");
    error.fields.forEach((item) => list.append(element("li", "", `${item.field}: ${item.message}`)));
    box.append(list);
  }
  if (error.matches && error.matches.length) {
    box.append(element("p", "", "아래 후보 중 정확한 건물명이나 주소를 직장 입력란에 넣어 주세요."));
    const list = element("ul", "");
    error.matches.forEach((item) => list.append(element("li", "", `${item.name} · ${item.address}`)));
    box.append(list);
  }
  if (error.code) box.append(element("p", "error-code", `오류 코드: ${error.code}`));
  results.replaceChildren(box);
}

function renderResult(data) {
  if (data.status === "error") { renderError(data.error || {}); return; }
  const fragment = document.createDocumentFragment();
  const matches = data.results || [];
  const summary = element("div", "result-summary");
  const heading = element("div", "");
  const h3 = element("h3", "");
  h3.append(document.createTextNode("조건에 맞는 후보 "), element("span", "result-count", `${matches.length}곳`));
  const stats = data.stats || {};
  heading.append(h3, element("p", "", `${stats.regions || 0}개 시군구 · 단지 ${stats.routed || 0}곳 통근 검증 · 총 ${stats.passed || 0}곳 통과`));
  summary.append(heading);
  fragment.append(summary);
  if (data.assumptions && data.assumptions.length) {
    const box = element("div", "assumptions");
    box.append(element("strong", "", "이렇게 가정했어요"));
    data.assumptions.forEach((text) => box.append(element("p", "", text)));
    fragment.append(box);
  }
  if (data.status === "partial") {
    const partial = element("div", "notice");
    partial.append(element("p", "", "일부 자료가 미확인인 상태예요. 확인된 후보를 먼저 보여드리며, 빠진 항목은 아래에서 확인할 수 있어요."));
    fragment.append(partial);
  }
  if (matches.length) matches.forEach((item) => fragment.append(renderCard(item, data.conditions)));
  else {
    const empty = element("div", "result-empty");
    empty.append(element("h3", "", "모든 조건을 통과한 후보를 찾지 못했어요"), element("p", "", "아래의 초과 이유를 보고 예산·통근 시간·지역 중 조정할 수 있는 조건을 확인해 보세요."));
    fragment.append(empty);
  }
  if (data.near_miss && data.near_miss.length) {
    const section = element("section", "near-section");
    section.append(element("h3", "section-label", "아깝게 놓친 후보"));
    data.near_miss.forEach((item) => {
      const card = element("div", "near-card");
      card.append(element("strong", "", item.name), element("p", "", item.why.join(" · ")));
      section.append(card);
    });
    fragment.append(section);
  }
  const details = element("details", "technical-details");
  details.append(element("summary", "", `확인 범위와 미확인 자료${data.unverified && data.unverified.length ? ` (${data.unverified.length}개)` : ""}`));
  const list = element("ul", "");
  if (data.coverage) list.append(element("li", "", data.coverage.description));
  if (data.coverage && data.coverage.bounded_search) list.append(element("li", "", "지역 또는 단지 수 한도가 적용되었습니다. 조사하지 않은 후보가 있을 수 있습니다."));
  (data.unverified || []).forEach((item) => list.append(element("li", "", `${item.name || item.region || item.query || "자료"}: ${item.error ? item.error.message : "미확인"}`)));
  (data.limitations || []).forEach((text) => list.append(element("li", "", text)));
  details.append(list);
  fragment.append(details);
  results.replaceChildren(fragment);
}

form.addEventListener("change", updateControls);
$("deposit").addEventListener("input", updateControls);
document.querySelectorAll("[data-preset]").forEach((button) => button.addEventListener("click", () => preset(button.dataset.preset)));
form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (searching || !form.reportValidity()) return;
  $("form-error").hidden = true;
  let conditions;
  try { conditions = collectConditions(); }
  catch (error) { $("form-error").textContent = error.message; $("form-error").hidden = false; return; }
  searching = true;
  form.setAttribute("aria-busy", "true");
  form.querySelectorAll("input,select,textarea").forEach((input) => { input.disabled = true; });
  $("submit-button").disabled = true;
  $("submit-label").textContent = "조건을 확인하고 있어요";
  document.querySelectorAll("[data-preset]").forEach((button) => { button.disabled = true; });
  results.classList.add("loading-result");
  statusBox.replaceChildren(element("span", "spinner"), element("span", "", "신규 계약과 출근 경로를 확인하고 있어요. 0초"));
  statusBox.hidden = false;
  document.querySelector(".results-panel").scrollIntoView({ behavior: "smooth", block: "start" });
  const started = Date.now();
  timer = setInterval(() => {
    statusBox.lastChild.textContent = `신규 계약과 출근 경로를 확인하고 있어요. ${Math.floor((Date.now() - started) / 1000)}초`;
  }, 1000);
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 255000);
  try {
    const response = await fetch("/api/ui/search", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(conditions), signal: controller.signal });
    const data = await response.json();
    clearInterval(timer);
    if (!response.ok && !data.error) throw new Error("검색 요청을 완료하지 못했어요.");
    renderResult(data);
    statusBox.replaceChildren(element("span", "", data.status === "error" ? "입력 또는 연결 설정을 확인해 주세요."
      : `조회가 끝났어요 · ${Math.max(1, Math.round((Date.now() - started) / 1000))}초 소요`));
  } catch (error) {
    clearInterval(timer);
    renderError({ message: error.name === "AbortError" ? "응답을 기다리는 시간이 길어졌어요. 탐색 지역을 줄여 다시 실행해 주세요. 서버에서는 기존 조회를 마무리하고 있을 수 있습니다." : "서버에 연결하지 못했어요. 서버가 켜져 있는지 확인한 뒤 다시 실행해 주세요." });
    statusBox.hidden = true;
  } finally {
    clearTimeout(timeout);
    clearInterval(timer);
    searching = false;
    form.removeAttribute("aria-busy");
    form.querySelectorAll("input,select,textarea").forEach((input) => { input.disabled = false; });
    updateControls();
    results.classList.remove("loading-result");
    $("submit-button").disabled = false;
    $("submit-label").textContent = "조건에 맞는 집 찾기";
    document.querySelectorAll("[data-preset]").forEach((button) => { button.disabled = false; });
  }
});

preset("couple", false);
connections();
