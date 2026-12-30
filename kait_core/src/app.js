"use strict";

const qs = (selector, root = document) => root.querySelector(selector);
const qsa = (selector, root = document) => [...root.querySelectorAll(selector)];
const appShell = qs("#appShell");
const surfaceLoading = qs("#surfaceLoading");
const surfaceFailure = qs("#surfaceFailure");
const surfaceFailureDetails = qs("#surfaceFailureDetails");
const offlineBanner = qs("#offlineBanner");
const hostMode = qs("#hostMode");
const hostEnvironment = window.kaitCore?.environment;
const windowControls = window.kaitCore?.windowControls;
let surfaceFailed = false;
let activeCatalogState = "ready";

function renderSurfaceFailure(reason) {
  if (surfaceFailed) return;
  surfaceFailed = true;
  console.error("KAIT Client renderer initialization failed", reason);
  document.body.dataset.surfaceState = "error";
  appShell?.setAttribute("aria-busy", "false");
  if (appShell) appShell.inert = true;
  if (surfaceLoading) surfaceLoading.hidden = true;
  if (surfaceFailureDetails) {
    surfaceFailureDetails.textContent = "Renderer initialization did not complete. Account, delivery, Engine, and release state remain unknown.";
  }
  if (surfaceFailure) surfaceFailure.hidden = false;
  requestAnimationFrame(() => qs("#reloadSurface")?.focus());
}

function markSurfaceReady() {
  if (surfaceFailed) return;
  document.body.dataset.surfaceState = "ready";
  appShell?.setAttribute("aria-busy", "false");
  if (appShell) appShell.inert = false;
  if (surfaceLoading) surfaceLoading.hidden = true;
}

function updateConnectivity({ announce = false } = {}) {
  const offline = activeCatalogState === "offline" || navigator.onLine === false;
  document.body.classList.toggle("is-offline", offline);
  document.body.dataset.connectivity = offline ? "offline" : "online";
  if (offlineBanner) offlineBanner.hidden = !offline;
  if (announce && catalogStatusAnnouncer) {
    catalogStatusAnnouncer.textContent = offline
      ? "네트워크 연결이 끊겼습니다. 현재 demo 상태를 account 또는 catalog authority로 해석하지 않습니다."
      : "네트워크 연결이 복구되었습니다. 실제 authority 상태는 여전히 확인되지 않았습니다.";
  }
}

window.addEventListener("error", (event) => {
  if (event instanceof ErrorEvent && (event.error || event.message)) renderSurfaceFailure(event.error || event.message);
});
window.addEventListener("unhandledrejection", (event) => renderSurfaceFailure(event.reason));
window.addEventListener("online", () => updateConnectivity({ announce: true }));
window.addEventListener("offline", () => updateConnectivity({ announce: true }));
qs("#reloadSurface")?.addEventListener("click", () => window.location.reload());

if (hostEnvironment?.host === "electron") {
  document.body.dataset.host = "electron";
  if (hostMode) hostMode.textContent = `Consumer Preview · Electron host · ${hostEnvironment.platform}`;
} else {
  qsa(".window-button").forEach((button) => {
    button.disabled = true;
    button.setAttribute("aria-disabled", "true");
  });
}

qs("#windowMinimize")?.addEventListener("click", () => windowControls?.minimize());
qs("#windowMaximize")?.addEventListener("click", () => windowControls?.maximize());
qs("#windowClose")?.addEventListener("click", () => windowControls?.close());

const pages = qsa(".page");
const navigationItems = qsa(".nav-item[data-page]");
const pageTitle = qs("#pageTitle");
const mainContent = qs("#mainContent");
const sidebar = qs("#primarySidebar");
const sidebarScrim = qs("#sidebarScrim");
const menuButton = qs("#menuButton");
let activePage = "store";

function closeSidebar({ restoreFocus = false } = {}) {
  sidebar?.classList.remove("open");
  sidebarScrim?.classList.remove("show");
  menuButton?.setAttribute("aria-expanded", "false");
  if (restoreFocus) menuButton?.focus();
}

function openSidebar() {
  sidebar?.classList.add("open");
  sidebarScrim?.classList.add("show");
  menuButton?.setAttribute("aria-expanded", "true");
  qs(".nav-item.active", sidebar)?.focus();
}

menuButton?.addEventListener("click", () => {
  if (sidebar?.classList.contains("open")) closeSidebar({ restoreFocus: true });
  else openSidebar();
});
qs("#sidebarClose")?.addEventListener("click", () => closeSidebar({ restoreFocus: true }));
sidebarScrim?.addEventListener("click", () => closeSidebar({ restoreFocus: true }));

function navigate(pageName, { focusMain = true } = {}) {
  const nextPage = qs(`#page-${pageName}`);
  if (!nextPage) return;
  activePage = pageName;
  pages.forEach((page) => {
    const isActive = page === nextPage;
    page.hidden = !isActive;
    page.classList.toggle("active", isActive);
  });
  navigationItems.forEach((item) => {
    const isActive = item.dataset.page === pageName;
    item.classList.toggle("active", isActive);
    if (isActive) item.setAttribute("aria-current", "page");
    else item.removeAttribute("aria-current");
  });
  pageTitle.textContent = nextPage.dataset.title || pageName;
  mainContent.scrollTop = 0;
  closeSidebar();
  if (focusMain) mainContent.focus({ preventScroll: true });
}

navigationItems.forEach((item) => item.addEventListener("click", () => navigate(item.dataset.page)));

const dialogBackdrop = qs("#dialogBackdrop");
const dialogs = qsa(".dialog[role='dialog']");
let activeDialog = null;
let dialogReturnFocus = null;

function dialogFocusable(dialog) {
  return qsa(
    "button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), a[href], [tabindex]:not([tabindex='-1'])",
    dialog,
  ).filter((element) => !element.hidden && element.getAttribute("aria-hidden") !== "true");
}

function openDialog(dialogOrId, trigger = document.activeElement) {
  const dialog = typeof dialogOrId === "string" ? qs(`#${dialogOrId}`) : dialogOrId;
  if (!dialog) return;
  const replacingDialog = activeDialog && activeDialog !== dialog;
  if (replacingDialog) activeDialog.hidden = true;
  if (!replacingDialog) dialogReturnFocus = trigger instanceof HTMLElement ? trigger : null;
  activeDialog = dialog;
  dialog.hidden = false;
  dialogBackdrop.hidden = false;
  if (appShell) appShell.inert = true;
  document.body.classList.add("dialog-open");
  const preferred = qs("[autofocus]", dialog) || dialogFocusable(dialog)[0];
  requestAnimationFrame(() => preferred?.focus());
}

function closeDialog({ restoreFocus = true } = {}) {
  if (!activeDialog) return;
  activeDialog.hidden = true;
  dialogBackdrop.hidden = true;
  document.body.classList.remove("dialog-open");
  activeDialog = null;
  if (appShell && !surfaceFailed) appShell.inert = false;
  if (restoreFocus && dialogReturnFocus?.isConnected && !dialogReturnFocus.hidden) dialogReturnFocus.focus();
  dialogReturnFocus = null;
}

qsa("[data-close-dialog]").forEach((button) => button.addEventListener("click", () => closeDialog()));
dialogBackdrop?.addEventListener("click", () => closeDialog());

const productData = {
  strategy: {
    title: "사업전략 리서치 팀",
    icon: "S",
    iconClass: "product-art-blue",
    state: "Entitlement unknown",
    stateClass: "status-warning",
    description: "시장·경쟁 자료를 찾고 근거 중심 전략 보고서로 정리하는 demo AI App projection입니다.",
    access: "Browser 탐색, OpenAI text processing, 사용자가 선택한 결과 폴더 쓰기.",
    requirements: [
      ["KAIT account session", "Unavailable"],
      ["Entitlement authority", "Unknown"],
      ["Signed artifact / integrity", "Unchecked"],
      ["KAIT Engine + Browser capability", "Not connected"],
      ["App-specific permissions", "Not requested"],
    ],
  },
  documents: {
    title: "회의·문서 정리 전문가",
    icon: "D",
    iconClass: "product-art-violet",
    state: "Signature unchecked",
    stateClass: "status-warning",
    description: "선택한 파일과 녹취를 결정사항, 할 일, 공유 문서로 바꾸는 demo AI App projection입니다.",
    access: "OpenAI text processing, 사용자가 선택한 입력 폴더 읽기, 결과 폴더 쓰기.",
    requirements: [
      ["KAIT account session", "Unavailable"],
      ["Entitlement authority", "Unknown"],
      ["Signed artifact / integrity", "Unchecked"],
      ["KAIT Engine + document capability", "Not connected"],
      ["Folder-scoped permissions", "Not requested"],
    ],
  },
  automation: {
    title: "반복업무 자동화 팀",
    icon: "A",
    iconClass: "product-art-green",
    state: "Connection missing",
    stateClass: "status-danger",
    description: "반복 흐름을 진단하고 승인 가능한 단계로 자동화 설계를 만드는 demo AI App projection입니다.",
    access: "Google Drive 읽기, Sheets 초안 만들기, 제출·발송·결제 전 사용자 승인.",
    requirements: [
      ["KAIT account session", "Unavailable"],
      ["Entitlement authority", "Unknown"],
      ["Signed artifact / integrity", "Unchecked"],
      ["KAIT Engine + automation capability", "Not connected"],
      ["Google Workspace connection", "Missing"],
      ["App-specific permissions", "Not requested"],
    ],
  },
};

function renderRequirements(container, requirements) {
  container.replaceChildren(
    ...requirements.map(([label, state]) => {
      const row = document.createElement("div");
      row.className = "requirement-item";
      const dot = document.createElement("i");
      dot.className = "mini-dot mini-dot-warning";
      dot.setAttribute("aria-hidden", "true");
      const copy = document.createElement("span");
      copy.textContent = label;
      const status = document.createElement("strong");
      status.textContent = state;
      row.append(dot, copy, status);
      return row;
    }),
  );
}

function openProduct(productId, trigger) {
  const product = productData[productId];
  if (!product) return;
  qs("#productDialogTitle").textContent = product.title;
  qs("#productDialogDescription").textContent = product.description;
  qs("#productAccess").textContent = product.access;
  const icon = qs("#productDialogIcon");
  icon.textContent = product.icon;
  icon.className = `library-icon ${product.iconClass}`;
  const state = qs("#productDialogState");
  state.textContent = product.state;
  state.className = `status-badge ${product.stateClass}`;
  renderRequirements(qs("#productRequirements"), product.requirements);
  openDialog("productDialog", trigger);
}

qsa("[data-product-detail]").forEach((button) => {
  button.addEventListener("click", () => openProduct(button.dataset.productDetail, button));
});

const unavailableContent = {
  account: {
    title: "계정 authority가 연결되지 않았습니다.",
    description: "이 preview에는 실제 sign-in provider와 session persistence가 없습니다. 로그인 또는 entitlement 확인을 완료한 것처럼 표시하지 않습니다.",
    requirements: [["Authenticated account authority", "Unavailable"], ["Session persistence", "Unavailable"], ["Entitlement projection", "Unavailable"]],
  },
  delivery: {
    title: "Delivery와 install service가 연결되지 않았습니다.",
    description: "다운로드 queue, 저장 위치, signed artifact verification, 설치 상태를 소유하는 service evidence가 없어 작업을 만들 수 없습니다.",
    requirements: [["Valid entitlement", "Unknown"], ["Signed artifact metadata", "Unavailable"], ["Download / install service", "Unavailable"], ["Storage authority", "Unknown"]],
  },
  connection: {
    title: "실제 provider 연결을 시작할 수 없습니다.",
    description: "Account-scoped connector authority와 공식 OAuth flow가 이 shell에 연결되지 않았습니다.",
    requirements: [["Authenticated account", "Unavailable"], ["Connector authority", "Unavailable"], ["Validated OAuth flow", "Unavailable"]],
  },
  permission: {
    title: "App별 권한 요청이 아직 존재하지 않습니다.",
    description: "설치되고 서명 검증된 AI App manifest가 없으므로 권한 목적과 범위를 canonical하게 승인할 수 없습니다.",
    requirements: [["Installed verified AI App", "Unavailable"], ["Signed permission manifest", "Unavailable"], ["Permission authority", "Unavailable"]],
  },
  data: {
    title: "데이터 inventory authority가 연결되지 않았습니다.",
    description: "로컬 저장 경로와 App별 데이터 owner를 확인하지 않은 상태에서 export 또는 삭제 성공을 주장하지 않습니다.",
    requirements: [["Engine storage projection", "Unavailable"], ["Account data projection", "Unavailable"], ["Destructive-action receipt", "Unavailable"]],
  },
  diagnostics: {
    title: "Readiness diagnostics는 후속 checkpoint 대상입니다.",
    description: "현재는 정적 consumer shell만 존재하며 Engine health, capability, release evidence를 조회하는 API가 연결되지 않았습니다.",
    requirements: [["KAIT Engine health projection", "Unavailable"], ["Capability negotiation", "Unavailable"], ["Release evidence", "execute_ready=false"]],
  },
  launch: {
    title: "AI App을 획득·설치·실행할 수 없습니다.",
    description: "Launch readiness는 모든 authority 조건의 conjunction입니다. 하나라도 unknown이면 READY로 승격하지 않습니다.",
    requirements: [["Account", "Unavailable"], ["Entitlement", "Unknown"], ["Installation", "Unknown"], ["Signature / integrity", "Unchecked"], ["KAIT Engine", "Not connected"], ["Connections / permissions", "Not approved"]],
  },
};

function openUnavailable(type, trigger) {
  const content = unavailableContent[type] || unavailableContent.launch;
  qs("#unavailableDialogTitle").textContent = content.title;
  qs("#unavailableDialogDescription").textContent = content.description;
  renderRequirements(qs("#unavailableRequirements"), content.requirements);
  openDialog("unavailableDialog", trigger);
}

qsa("[data-unavailable]").forEach((button) => {
  button.addEventListener("click", () => openUnavailable(button.dataset.unavailable, button));
});

qs("#previewDetailsButton")?.addEventListener("click", (event) => openUnavailable("launch", event.currentTarget));
qs("#startOnboardingButton")?.addEventListener("click", (event) => openDialog("onboardingDialog", event.currentTarget));
qs("#profileButton")?.addEventListener("click", (event) => openDialog("profileDialog", event.currentTarget));

const catalogSearch = qs("#catalogSearch");
const categoryButtons = qsa("[data-category]");
const productCards = qsa(".product-card[data-product]");
const productGrid = qs("#productGrid");
const resultCount = qs("#catalogResultCount");
const catalogEmpty = qs("#catalogEmpty");
const catalogEmptyTitle = qs("#catalogEmptyTitle");
const catalogEmptyDescription = qs("#catalogEmptyDescription");
const clearCatalogFilters = qs("#clearCatalogFilters");
const catalogStateSelect = qs("#catalogStateSelect");
const catalogStatusAnnouncer = qs("#catalogStatusAnnouncer");
const catalogStatePanel = qs("#catalogStatePanel");
const catalogStateIcon = qs("#catalogStateIcon");
const catalogStateTitle = qs("#catalogStateTitle");
const catalogStateDescription = qs("#catalogStateDescription");
const catalogRetryButton = qs("#catalogRetryButton");
const storePage = qs("#page-store");
let activeCategory = "all";

const catalogStateDefinitions = Object.freeze({
  ready: {
    title: "",
    description: "",
    icon: "",
    panelClass: "",
    announcement: "Demo catalog가 준비되었습니다. 이 항목들은 실제 account 또는 entitlement authority가 아닙니다.",
  },
  loading: {
    title: "Demo catalog 상태를 확인하고 있습니다.",
    description: "Shell은 사용할 수 있지만 catalog, account, entitlement 또는 설치 가능 여부는 아직 확인된 것으로 표시하지 않습니다.",
    icon: "…",
    panelClass: "state-panel-info",
    announcement: "Catalog loading preview. 현재 항목과 실행 가능 상태는 확인되지 않았습니다.",
  },
  empty: {
    title: "현재 표시할 demo 항목이 없습니다.",
    description: "빈 결과는 소유권이나 설치 상태를 뜻하지 않습니다. 실제 catalog authority는 이 checkpoint에 연결되지 않았습니다.",
    icon: "○",
    panelClass: "",
    announcement: "Catalog empty preview. 표시할 demo 항목이 없습니다.",
  },
  offline: {
    title: "오프라인 catalog preview입니다.",
    description: "아래 항목은 로컬 demo fixture이며 cached entitlement 또는 최신 catalog authority가 아닙니다. 획득, 설치, 실행은 계속 차단됩니다.",
    icon: "↯",
    panelClass: "state-panel-warning",
    announcement: "Catalog offline preview. 로컬 demo 항목만 표시하며 current authority는 확인할 수 없습니다.",
  },
  error: {
    title: "Demo catalog를 표시하지 못했습니다.",
    description: "실패를 빈 catalog나 성공 상태로 바꾸지 않습니다. 실제 catalog owner와 retry contract가 연결될 때까지 상태는 unavailable입니다.",
    icon: "!",
    panelClass: "state-panel-danger",
    announcement: "Catalog error preview. Catalog 상태를 확인할 수 없으며 획득, 설치, 실행은 차단됩니다.",
  },
});

function announceCatalogStatus(message) {
  if (!catalogStatusAnnouncer) return;
  catalogStatusAnnouncer.textContent = "";
  requestAnimationFrame(() => {
    catalogStatusAnnouncer.textContent = message;
  });
}

function setCatalogControlsDisabled(disabled) {
  if (catalogSearch) catalogSearch.disabled = disabled;
  categoryButtons.forEach((button) => {
    button.disabled = disabled;
    button.setAttribute("aria-disabled", String(disabled));
  });
}

function applyCatalogFilters({ announce = true } = {}) {
  if (activeCatalogState !== "ready" && activeCatalogState !== "offline") return 0;
  const query = catalogSearch?.value.trim().toLocaleLowerCase("ko") || "";
  let visibleCount = 0;
  productCards.forEach((card) => {
    const categoryMatch = activeCategory === "all" || card.dataset.category === activeCategory;
    const searchMatch = !query || card.dataset.search.toLocaleLowerCase("ko").includes(query);
    const visible = categoryMatch && searchMatch;
    card.hidden = !visible;
    if (visible) visibleCount += 1;
  });
  if (resultCount) resultCount.textContent = `${visibleCount}개 demo 항목`;
  if (catalogEmptyTitle) catalogEmptyTitle.textContent = "일치하는 demo 항목이 없습니다.";
  if (catalogEmptyDescription) catalogEmptyDescription.textContent = "검색어를 줄이거나 다른 카테고리를 선택하세요.";
  if (clearCatalogFilters) clearCatalogFilters.hidden = false;
  if (catalogEmpty) catalogEmpty.hidden = visibleCount !== 0;
  if (announce) announceCatalogStatus(`${visibleCount}개의 demo 항목이 검색 조건과 일치합니다.`);
  return visibleCount;
}

function renderCatalogState({ announce = true } = {}) {
  const definition = catalogStateDefinitions[activeCatalogState];
  const interactive = activeCatalogState === "ready" || activeCatalogState === "offline";
  document.body.dataset.catalogState = activeCatalogState;
  storePage?.setAttribute("aria-busy", String(activeCatalogState === "loading"));
  setCatalogControlsDisabled(!interactive);
  if (catalogStateSelect) catalogStateSelect.value = activeCatalogState;
  if (catalogStatePanel) {
    catalogStatePanel.className = `catalog-state-panel state-panel ${definition.panelClass}`.trim();
    catalogStatePanel.hidden = activeCatalogState === "ready" || activeCatalogState === "empty";
  }
  if (catalogStateIcon) catalogStateIcon.textContent = definition.icon;
  if (catalogStateTitle) catalogStateTitle.textContent = definition.title;
  if (catalogStateDescription) catalogStateDescription.textContent = definition.description;
  if (catalogRetryButton) catalogRetryButton.hidden = activeCatalogState !== "error";
  if (productGrid) productGrid.hidden = !interactive;
  if (catalogEmpty) catalogEmpty.hidden = true;

  if (activeCatalogState === "ready" || activeCatalogState === "offline") {
    const visibleCount = applyCatalogFilters({ announce: false });
    if (activeCatalogState === "offline" && resultCount) {
      resultCount.textContent = `${visibleCount}개 local demo 항목 · offline`;
    }
  } else if (activeCatalogState === "loading") {
    if (resultCount) resultCount.textContent = "Catalog loading";
  } else if (activeCatalogState === "empty") {
    if (resultCount) resultCount.textContent = "0개 demo 항목";
    if (catalogEmptyTitle) catalogEmptyTitle.textContent = definition.title;
    if (catalogEmptyDescription) catalogEmptyDescription.textContent = definition.description;
    if (clearCatalogFilters) clearCatalogFilters.hidden = true;
    if (catalogEmpty) catalogEmpty.hidden = false;
  } else if (activeCatalogState === "error") {
    if (resultCount) resultCount.textContent = "Catalog unavailable";
  }

  updateConnectivity();
  if (announce) announceCatalogStatus(definition.announcement);
}

function setCatalogState(nextState, { announce = true } = {}) {
  if (!Object.hasOwn(catalogStateDefinitions, nextState)) return false;
  activeCatalogState = nextState;
  renderCatalogState({ announce });
  return true;
}

catalogSearch?.addEventListener("input", () => applyCatalogFilters());
categoryButtons.forEach((button) => {
  button.addEventListener("click", () => {
    activeCategory = button.dataset.category;
    categoryButtons.forEach((candidate) => {
      const active = candidate === button;
      candidate.classList.toggle("active", active);
      candidate.setAttribute("aria-pressed", String(active));
    });
    applyCatalogFilters();
  });
});
clearCatalogFilters?.addEventListener("click", () => {
  catalogSearch.value = "";
  activeCategory = "all";
  categoryButtons.forEach((button) => {
    const active = button.dataset.category === "all";
    button.classList.toggle("active", active);
    button.setAttribute("aria-pressed", String(active));
  });
  applyCatalogFilters();
  catalogSearch.focus();
});
catalogStateSelect?.addEventListener("change", () => setCatalogState(catalogStateSelect.value));
catalogRetryButton?.addEventListener("click", () => {
  setCatalogState("ready");
  catalogStateSelect?.focus();
});

qsa(".segmented-control button").forEach((button) => {
  button.addEventListener("click", () => {
    qsa(".segmented-control button").forEach((candidate) => {
      const active = candidate === button;
      candidate.classList.toggle("active", active);
      candidate.setAttribute("aria-pressed", String(active));
    });
    showToast("Library demo filter만 전환했습니다. 실제 entitlement 상태는 변경되지 않았습니다.");
  });
});

qsa(".settings-nav button").forEach((button) => {
  button.addEventListener("click", () => {
    qsa(".settings-nav button").forEach((candidate) => candidate.classList.toggle("active", candidate === button));
    if (button.textContent.trim() !== "General") {
      showToast(`${button.textContent.trim()} 설정은 후속 service checkpoint에서 연결됩니다.`);
    }
  });
});

const compactToggle = qs("#compactToggle");
const motionToggle = qs("#motionToggle");
compactToggle?.addEventListener("change", () => {
  document.body.classList.toggle("compact-density", compactToggle.checked);
  showToast(`Compact density를 이 preview session에서 ${compactToggle.checked ? "켰습니다" : "껐습니다"}.`);
});
motionToggle?.addEventListener("change", () => {
  document.body.classList.toggle("reduce-motion", motionToggle.checked);
  showToast(`Reduce motion을 이 preview session에서 ${motionToggle.checked ? "켰습니다" : "껐습니다"}.`);
});

const toastRegion = qs("#toastRegion");
let toastTimer = null;
function showToast(message) {
  toastRegion.textContent = message;
  toastRegion.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toastRegion.classList.remove("show"), 2600);
}

function handleDialogKeydown(event) {
  if (!activeDialog) return;
  if (event.key === "Escape") {
    event.preventDefault();
    closeDialog();
    return;
  }
  if (event.key !== "Tab") return;
  const focusable = dialogFocusable(activeDialog);
  if (!focusable.length) {
    event.preventDefault();
    activeDialog.focus();
    return;
  }
  const first = focusable[0];
  const last = focusable[focusable.length - 1];
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
}

document.addEventListener("keydown", (event) => {
  handleDialogKeydown(event);
  if (activeDialog) return;
  if (event.key === "Escape" && sidebar?.classList.contains("open")) {
    closeSidebar({ restoreFocus: true });
    return;
  }
  if ((event.ctrlKey || event.metaKey) && event.key.toLocaleLowerCase() === "k") {
    event.preventDefault();
    if (activePage !== "store") navigate("store", { focusMain: false });
    catalogSearch?.focus();
  }
});

const narrowLayout = window.matchMedia("(max-width: 860px)");
narrowLayout.addEventListener?.("change", (event) => {
  if (!event.matches) closeSidebar();
});

Object.defineProperty(window, "kaitClientPreview", {
  value: Object.freeze({ setCatalogState }),
  configurable: false,
  enumerable: false,
  writable: false,
});

const requestedCatalogState = new URLSearchParams(window.location.search).get("catalogState") || "ready";
setCatalogState(requestedCatalogState, { announce: false });
requestAnimationFrame(markSurfaceReady);
