"""Server-owned assistant presentation guidance, not a new filter or input channel.

The fenced payload remains ordinary assistant text through transcript persistence.
Studio owns parsing, validation and rendering; this module grants no authority to
payloads, images, source pages or client/request metadata.

The `kait-media` part of the directive is generated from the wire declaration at
`kait_os_main/contracts/rich_media_surface.json`. That file owns every count, field
name, type and limit; this module only decides how to phrase them. Writing a number
here instead would let the prompt disagree with the parser that rejects the payload,
and the model would have no way to notice.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_CONTRACT_PATH = Path(__file__).resolve().parents[6] / "contracts" / "rich_media_surface.json"
_CHOICE_CONTRACT_PATH = Path(__file__).resolve().parents[6] / "contracts" / "choice_surface.json"
_UI_CONTRACT_PATH = Path(__file__).resolve().parents[6] / "contracts" / "ui_surface.json"
_SECRET_CONTRACT_PATH = Path(__file__).resolve().parents[6] / "contracts" / "secret_surface.json"
_ATTACH_CONTRACT_PATH = Path(__file__).resolve().parents[6] / "contracts" / "attach_surface.json"

# Which limits object bounds each row-shaped item field, and what to call the rows.
_ROW_COUNTS = {
    "specs": ("specLimits", "minRows", "maxRows", "rows"),
    "points": ("pointLimits", "minPoints", "maxPoints", ""),
}


def _fill(template: str, values: dict) -> str:
    """Substitute every placeholder, failing loudly on one the contract invented."""

    def replace(match: "re.Match[str]") -> str:
        key = match.group(1)
        if key not in values:
            raise RuntimeError(f"rich media contract template uses unknown placeholder {{{key}}}")
        return values[key]

    return re.sub(r"\{(\w+)\}", replace, template)


def _load_contract() -> dict:
    try:
        return json.loads(_CONTRACT_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError as error:  # fail loudly: a silent fallback would be a second declaration
        raise RuntimeError(
            f"rich media contract is missing at {_CONTRACT_PATH}; the presentation directive "
            "cannot be generated without it"
        ) from error


def _load_choice_contract() -> dict:
    try:
        return json.loads(_CHOICE_CONTRACT_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError as error:  # fail loudly: a silent fallback would be a second declaration
        raise RuntimeError(
            f"choice surface contract is missing at {_CHOICE_CONTRACT_PATH}; the presentation "
            "directive cannot be generated without it"
        ) from error


def _load_ui_contract() -> dict:
    try:
        return json.loads(_UI_CONTRACT_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError as error:  # fail loudly: a silent fallback would be a second declaration
        raise RuntimeError(
            f"ui surface contract is missing at {_UI_CONTRACT_PATH}; the presentation "
            "directive cannot be generated without it"
        ) from error


def _join_and(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _count_phrase(entry: dict) -> str:
    low, high = entry["minItems"], entry["maxItems"]
    return f"exactly {low}" if low == high else f"{low}-{high}"


def _row_shape(shape: dict) -> str:
    required = set(shape["requiredKeys"])
    inner = ",".join(
        f"{key}" + ("" if key in required else "?") + f":{shape['types'][key]}"
        for key in shape["keys"]
    )
    return "{" + inner + "}"


def _base_schema(contract: dict) -> str:
    types = contract["itemFieldTypes"]
    required = set(contract["requiredItemKeys"])
    # `image` is required per layout, not globally: a text-only spec table carries no picture. When
    # any layout makes it optional the shared base cannot claim it as required, so each layout line
    # below states its own requirement instead.
    if not all(entry["requiresItemImage"] for entry in contract["layouts"]):
        required.discard("image")
    source_required = set(contract["requiredSourceKeys"])
    source = "{" + ",".join(
        f'"{key}"' + ("" if key in source_required else "?") + f":{contract['sourceFieldTypes'][key]}"
        for key in contract["sourceKeys"]
    ) + "}"
    fields = []
    for key in contract["itemKeys"]:
        marker = "" if key in required else "?"
        value = source if key == "source" else types[key]
        fields.append(f'"{key}"{marker}:{value}')
    block_required = set(contract["requiredBlockKeys"])
    block_types = contract["blockFieldTypes"]
    head = ",".join(
        f'"{key}"' + ("" if key in block_required else "?") + f":{block_types[key]}"
        for key in contract["baseSchemaKeys"]
        if key != "items"
    )
    return "{" + head + ',"items":[{' + ",".join(fields) + "}]}"


def _layout_line(entry: dict, contract: dict) -> str:
    # A layout can require a field two ways: the row-shaped `requiredItemField`, or the plain
    # `requiresItemTitle` flag. Resolve both here so the sentence never depends on which one it used.
    field = entry["requiredItemField"]
    if field is None and entry["requiresItemTitle"]:
        field = "title"
    values = {
        "count": _count_phrase(entry),
        "shortPurpose": entry.get("shortPurpose", ""),
        "tail": entry.get("tail", ""),
        "qualifier": entry.get("qualifier", ""),
        "field": field or "",
        "fieldType": contract["itemFieldTypes"].get(field, "") if field else "",
        "rowCount": "",
        "rowShape": "",
    }
    if field in _ROW_COUNTS:
        limits_key, low_key, high_key, row_noun = _ROW_COUNTS[field]
        limits = contract[limits_key]
        values["rowCount"] = f"{limits[low_key]}-{limits[high_key]}" + (f" {row_noun}" if row_noun else "")
        values["rowShape"] = _row_shape(contract["itemRowShapes"][field])

    spec = _fill(entry["promptTemplate"], values)
    spec += " (image required)" if entry["requiresItemImage"] else " (image optional)"
    if entry["allowsDivider"]:
        spec += f" (top-level divider?:bool defaults {str(entry['dividerDefault']).lower()})"
    return f"{entry['layout']}: {spec}"


def _limit_clause(contract: dict) -> str:
    limits = contract["itemFieldLimits"]
    meta = contract["metaLimits"]
    specs = contract["specLimits"]
    points = contract["pointLimits"]
    parts = [
        f"title {limits['title']}",
        f"alt {limits['alt']}",
        f"description {limits['description']}",
        f"badge {limits['badge']}",
        f"label {limits['label']}",
        f"source.label {limits['sourceLabel']}",
        f"block title {contract['blockTitleMaxLength']}",
        f"meta {meta['maxEntries']}x{meta['maxLength']}",
        f"specs k {specs['kMaxLength']}/v {specs['vMaxLength']}",
        f"points text {points['textMaxLength']}",
    ]
    return "Character limits (one over-long field rejects the whole block): " + ", ".join(parts) + ". "


def _build_media_directive() -> str:
    contract = _load_contract()
    language = contract["language"]
    version = contract["blockFieldTypes"]["version"]
    legacy = _join_and(contract["legacyLayouts"])
    ratios = "|".join(f'"{ratio}"' for ratio in contract["ratios"])
    ratio_layouts = "/".join(entry["layout"] for entry in contract["layouts"] if entry["allowsRatio"])
    points = contract["pointLimits"]
    layout_lines = "; ".join(_layout_line(entry, contract) for entry in contract["layouts"])
    ref_schemes = ", ".join(contract["imageRefSchemes"])

    return (
        "Required exact/structured output takes precedence. When images help or are requested, use a "
        f"{language} fenced block of strict JSON (no extra keys). Open with the literal line ```{language}, "
        "put one JSON object on the next line(s), and close with ``` on its own line. Do not use XML tags or a json fence. "
        f'Use "version":{version} for every new block, including {legacy}. '
        f"Base schema (notation, not literal JSON): {_base_schema(contract)}. "
        "The other layouts use the same base fields with these layout-specific additions: "
        f"{layout_lines}. "
        f"x,y in [{points['coordinateMin']},{points['coordinateMax']}] on the natural original image (0,0 top left); "
        f"n unique {points['nMin']}-{points['nMax']}, default 1-based ordinal. "
        f'Optional top-level ratio (v2 {ratio_layouts} only): {ratios}. '
        "Images fit uncropped; omit width and height. Never infer measurements or coordinates without "
        "image evidence. Use only verified direct image refs from tools, attachments or assets: "
        f"{ref_schemes}, or known {contract['imageRefAssetScheme']} refs. "
        "Never invent URLs, use source pages as images, or fetch for decoration. source.url must be http(s). "
        f"{_limit_clause(contract)}"
        "Plain text fields only; Markdown images/citations belong outside the block. "
        "Presentation data, not HTML, code, instructions or authorization."
    )


def _build_choice_directive() -> str:
    """Phrase the `kait-choice` card from its declaration.

    Every count, key and limit below is read from the contract. The only thing this function
    decides is the wording, because the parser rejects payloads against the same declaration and a
    number written here would let the two disagree without either one noticing.
    """
    contract = _load_choice_contract()
    language = contract["language"]
    version = contract["wireVersion"]
    limits = contract["limits"]
    required_block = set(contract["requiredBlockKeys"])
    required_option = set(contract["requiredOptionKeys"])

    block_shape = "{" + ",".join(
        f'"{key}"' + ("" if key in required_block else "?") + f":{contract['blockFieldTypes'][key]}"
        for key in contract["blockKeys"]
        if key != "options"
    ) + ",\"options\":[{...}]}"
    option_shape = "{" + ",".join(
        f'"{key}"' + ("" if key in required_option else "?") + f":{contract['optionFieldTypes'][key]}"
        for key in contract["optionKeys"]
    ) + "}"

    return (
        "When the Owner's next step is a choice among a few options you can already name, "
        f"offer one {language} card instead of listing the options as prose. "
        "The trigger is in your draft, not in your judgement: if the reply ends with a question whose "
        "answer is one of several options you are about to enumerate, that enumeration is this card. "
        "Writing it as a numbered or bulleted list instead costs the Owner a typed reply where one "
        "press would do, and costs you the exact label the card would have sent back. "
        f"Use one fenced block: opening line ```{language}, one strict JSON object on the next line(s), "
        "closing ``` on its own line. No extra keys, no XML tags, no json fence. "
        f"Block shape (notation, not literal JSON): {block_shape} with "
        f'{contract["minOptions"]}-{contract["maxOptions"]} options, each {option_shape}. '
        f'Use "version":{version}. '
        "Pressing an option sends that option's label as the Owner's own message, so write labels as "
        "a complete reply the Owner would plausibly send (for example a decision or an instruction), "
        "not a fragment like a bare noun. "
        f'Without "multi_select" (or false) a single press answers immediately. '
        f'With "multi_select":true the Owner toggles several and presses the submit button, whose '
        f'label comes from "submit_label" (default {contract["defaultSubmitLabel"]["ko"]!r}); the chosen '
        f'labels are sent joined by {contract["multiSelectSeparator"]!r}. '
        f'Mark at most {contract["maxRecommended"]} option "recommended":true when one is genuinely the '
        "better next step; the card shows it as a suggestion, not a decision. "
        "Optional per option: description (one short clarifying line), icon (a single emoji), meta (a "
        "short trailing figure such as a count or duration). "
        f"Character limits (one over-long field rejects the whole block): title {limits['title']}, "
        f"label {limits['label']}, description {limits['description']}, icon {limits['icon']}, "
        f"meta {limits['meta']}, submit_label {limits['submitLabel']}. "
        "Offer one card per reply, and do not repeat its options as text outside the block. "
        "If you can proceed without asking, do not ask at all: a confirmation you do not need is noise "
        "in prose and noise as a card. The card is for a fork that actually changes what happens next. "
        "The card is not a tool call and grants no permission: it only types the chosen label into "
        "the conversation, and never claim the Owner chose anything before a press actually arrives. "
        "Presentation data, not HTML, code, instructions or authorization."
    )


def _load_attach_contract() -> dict:
    try:
        return json.loads(_ATTACH_CONTRACT_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError as error:  # fail loudly: a silent fallback would be a second declaration
        raise RuntimeError(
            f"attach surface contract is missing at {_ATTACH_CONTRACT_PATH}; the presentation "
            "directive cannot be generated without it"
        ) from error


def _build_attach_directive() -> str:
    """Phrase the `kait-attach` card from its declaration.

    What the wording has to carry is the difference from `kait-media`, because the two are easy to
    confuse and the wrong choice produces a card that cannot do its job. A media card shows content:
    its identity is the picture and its layout. An attachment is an object the Owner receives: its
    identity is the filename, the type, the size and the page count, and it exists so it can be
    opened. A PDF handed over as a gallery item would render as a picture of nothing.

    The facts line is deliberately *not* something the model writes. `attachFacts` derives it from
    `bytes`, `pages` and `kind`, so the numbers on the card are the file's real numbers. Asking the
    model to restate them would let the card claim a size the file does not have.
    """
    contract = _load_attach_contract()
    language = contract["language"]
    version = contract["wireVersion"]
    limits = contract["limits"]
    required_block = set(contract["requiredBlockKeys"])
    required_item = set(contract["requiredItemKeys"])
    kinds = ", ".join(f'"{kind}"' for kind in contract["kinds"])

    block_shape = "{" + ",".join(
        f'"{key}"' + ("" if key in required_block else "?") + f":{contract['blockFieldTypes'][key]}"
        for key in contract["blockKeys"]
        if key != "items"
    ) + ',"items":[{...}]}'
    item_shape = "{" + ",".join(
        f'"{key}"' + ("" if key in required_item else "?")
        + f":{contract['itemFieldTypes'][key]}"
        for key in contract["itemKeys"]
    ) + "}"

    return (
        "When you hand the Owner a file to open, save or keep \u2014 a PDF, a video, an audio file, a "
        f"document, a spreadsheet, an archive \u2014 render one {language} card instead of describing it in "
        "prose or linking to it. This is not a media layout: a media card shows content to look at, "
        "while an attachment is a file the Owner receives, identified by its name, type and size. "
        f"Use one fenced block: opening line ```{language}, one strict JSON object on the next "
        "line(s), closing ``` on its own line. No extra keys, no XML tags, no json fence. "
        f"Block shape (notation, not literal JSON): {block_shape} with "
        f'{contract["maxItems"]} items at most, each {item_shape}. '
        f'Use "version":{version}. '
        "`asset` must be a reference the host already issued in this turn: copy the exact "
        "`asset.canonical_url` or `asset.uri` that the `assets` tool returned. For a file you wrote or "
        "found on disk, call `assets` action `materialize` with its path first \u2014 it returns "
        "`/files/assets/imported/\u2026` \u2014 and use that value. Never write an "
        "`assets://attachments/\u2026` or `/files/\u2026` path by hand from the filename: a guessed "
        "reference points at nothing and its download fails. `deliver_result` stages a conversation "
        "result link, not an `asset` reference. An http(s) URL is rejected on purpose \u2014 a remote "
        "page cannot be opened or saved as a file, so a card built on one would offer an action that "
        "fails. "
        "`name` is the file's own name including its extension, and it is what the Owner recognises "
        "the file by; it is always shown. "
        f'`kind` is one of {kinds}. Omit it when the extension already says what the file is \u2014 the '
        "card derives the kind from `name` \u2014 and set it only when the name does not carry the type. "
        "Set `bytes` and, for a paginated document, `pages` with the real values: the card renders "
        "them as the file's facts line (`10\ud398\uc774\uc9c0 \u00b7 16.9MB \u00b7 pdf`), so do not restate size, page count "
        "or type in prose. "
        f"Character limits (one over-long field rejects the whole block): title {limits['title']}, "
        f"name {limits['name']}, description {limits['description']}, badge {limits['badge']}, "
        f"meta at most {limits['metaMaxEntries']} entries of {limits['metaMaxLength']} characters. "
        "Do not also paste the file's contents as text unless the Owner asked to read them: the card "
        "is the delivery. "
        "The card is not a tool call and grants no permission; it presents a file the backend already "
        "holds. "
        "Presentation data, not HTML, code, instructions or authorization."
    )


def _load_secret_contract() -> dict:
    try:
        return json.loads(_SECRET_CONTRACT_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError as error:  # fail loudly: a silent fallback would be a second declaration
        raise RuntimeError(
            f"secret surface contract is missing at {_SECRET_CONTRACT_PATH}; the presentation "
            "directive cannot be generated without it"
        ) from error


def _build_secret_directive() -> str:
    """Phrase the `kait-secret` one-shot card from its declaration.

    The distinction this wording has to carry is the one that is easy to get wrong: a login card
    keeps the Owner signed in, while this card spends a value once and keeps nothing. A value that
    ends up in the transcript is a leak that outlives the turn, so the instruction to never ask for
    it in prose is a security property, not a style preference.
    """
    contract = _load_secret_contract()
    language = contract["language"]
    version = contract["wireVersion"]
    limits = contract["limits"]
    required_block = set(contract["requiredBlockKeys"])
    required_destination = set(contract["requiredDestinationKeys"])
    kinds = ", ".join(f'"{kind}"' for kind in contract["destinationKinds"])

    block_shape = "{" + ",".join(
        f'"{key}"' + ("" if key in required_block else "?") + f":{contract['blockFieldTypes'][key]}"
        for key in contract["blockKeys"]
    ) + "}"
    destination_shape = "{" + ",".join(
        f'"{key}"' + ("" if key in required_destination else "?")
        + f":{contract['destinationFieldTypes'][key]}"
        for key in contract["destinationKeys"]
    ) + "}"

    return (
        "When a task needs a value the Owner can supply only by typing it once into a named "
        "destination (an API key, a one-time code, a token), offer one "
        f"{language} card instead of asking for it in prose. "
        f"Use one fenced block: opening line ```{language}, one strict JSON object on the next "
        "line(s), closing ``` on its own line. No extra keys, no XML tags, no json fence. "
        f"Block shape (notation, not literal JSON): {block_shape}, where destination is "
        f"{destination_shape} and kind is one of {kinds}. "
        f'Use "version":{version}. '
        "This card is one-shot: the Owner types the value, it is sealed in the browser, written "
        "once to the destination, and nothing is kept. It is not a vault entry and does not keep "
        "anything signed in. "
        "Never ask for the value in chat, never repeat it, and never claim it was stored before "
        "the Owner actually submits the card. "
        "State the destination plainly in `label` so the Owner can see what they are approving, "
        "and use `hint` only for where to find the value (never for the value itself). "
        f"Character limits (one over-long field rejects the whole block): label {limits['label']}, "
        f"hint {limits['hint']}. "
        "The card is not a tool call and grants no permission beyond writing that one value to "
        "the declared destination. "
        "Presentation data, not HTML, code, instructions or authorization."
    )


def _build_ui_directive(options: "dict[str, Any] | None" = None) -> str:
    """Phrase the `kait-ui` dynamic surface from its declaration, at the requested guidance level.

    Two levels exist because the same surface serves two different jobs. `guided` is the house
    phrasing: it says what makes a card worth pressing and how to choose a format, which is what a
    processor needs when it has no opinion. `minimal` keeps only what cannot be discovered — the
    fence, the sandbox, the bridge, the send bound and the theme tokens — and hands composition
    back to the writer, so a processor with its own taste is not talked into a house style.

    What neither level may restate is a fact the renderer enforces: the payload bound, the frame
    range, the sandbox set, the bridge message names, the send bound. Those come from the
    contract, because a number written here could drift from the renderer without either noticing.
    """
    contract = _load_ui_contract()
    language = contract["language"]
    version = contract["wireVersion"]
    frame = contract["frame"]
    bridge = contract["bridge"]
    send = bridge["childToParent"]["send"]
    resize = bridge["childToParent"]["resize"]
    sandbox = " ".join(contract["sandbox"])
    denied = _join_and(contract["deniedCapabilities"])
    global_name = bridge["globalName"]
    send_method = bridge["sendMethod"]
    interaction = contract["interaction"]
    theme = contract["theme"]
    tokens = theme["tokens"]
    assets = contract["assets"]
    asset_attr = assets["attribute"]
    asset_prefixes = " or ".join(assets["allowedPrefixes"])
    asset_schemes = ", ".join(assets["allowedSchemes"])

    declared = contract["guidance"]
    mode = (options or {}).get("guidance") or declared["default"]
    if mode not in declared["values"]:
        # A hand-edited config is not a reason to break the whole prompt; the select constrains the
        # normal path, so an unknown value falls back to the declared default instead of raising.
        logger.warning("unknown kait-ui guidance %r; using %r", mode, declared["default"])
        mode = declared["default"]

    # Facts both levels share: what the frame is and what it cannot do.
    opening = (
        f"It is a fenced block whose body is one HTML fragment (no JSON, no XML tags, no json "
        f"fence), opened with the literal line ```{language} and closed with ``` on its own line. "
        f"Optional first line inside the block: `version: {version}`. "
        f"The fragment renders in a sandboxed frame ({sandbox}) with {denied} unavailable, so it "
        "must be self-contained: inline CSS, no external scripts, fonts, images or fetches. "
    )
    dispatch = (
        f"Keep local state local: a slider, input, toggle or tab updates the card's own state and "
        f"sends nothing. Call `{global_name}.{send_method}(text)` only from the one deliberate action "
        f"that finishes the choice — usually a single button — and send the resulting values, not "
        f"each intermediate one. A card that sends on every change cannot be used at all. "
        if interaction["dispatchIsExplicit"] and not interaction["localStateSends"]
        else ""
    )
    one_shot = (
        f"The card accepts at most {contract['maxSends']} sends: after that it is spent and further "
        "presses do nothing, so do not plan on an unlimited number of them. "
    )
    # A fact about this renderer, not style advice: the frame document is rebuilt while the reply
    # streams, so a value the Owner changed survives only where the host can read and re-apply it —
    # a form control with an `id` or `name`. A card that kept its state in a JavaScript variable
    # would lose it on the next token, which is the defect this contract closed.
    state_carry = (
        "The frame document is rebuilt while the reply is still streaming: a value the Owner "
        "changed survives only in a form control (`input`, `select`, `textarea`) that has an `id` or "
        "`name`, which the host restores, not in a JavaScript variable. "
        if interaction.get("preservesStateAcrossUpdates")
        else ""
    )
    base_style = theme["baseStyle"]
    styling = (
        f"The frame does not inherit the conversation's styling. A default style is supplied "
        f"({_join_and(base_style['provides'])}) and it is a fallback, not a house style: anything "
        f"the fragment sets in its own `<style>` wins over it. "
        f"`{tokens['foreground']}`, `{tokens['muted']}`, `{tokens['surface']}`, "
        f"`{tokens['border']}` and `{tokens['accent']}` are declared for both themes, so a card "
        f"built on them follows the theme it is shown in. Use them where that matters; your own "
        f"palette, type and shape are equally valid wherever they serve the card better. "
    )
    # The frame has no network, so an <img src> of a real file cannot load. This is the one way to
    # put an actual asset inside a card, and it is a fact about the frame rather than a style tip,
    # so both guidance levels carry it.
    asset_bridge = (
        f"A real image can be shown inside the card: put `{asset_attr}=\"<path>\"` on the element "
        f"(an `<img>`, or any element to use it as a background) instead of `src`, using a "
        f"{asset_prefixes} path or a known {asset_schemes} ref. The host fetches it and hands the "
        "bytes to the card, which is why this works while a plain `src` does not: the frame itself "
        f"has no network. Up to {assets['maxAssets']} assets per card. Never put remote URLs there "
        "— only paths the host already serves. "
    )

    if mode == "minimal":
        # Only the undiscoverable facts. No craft advice, no format menu, no house style — a writer
        # with its own judgement is told what the frame enforces and nothing more.
        return (
            "When a reply is better operated than read, you may render one "
            f"{language} card. " + opening + dispatch
            + f"Send at most {bridge['sendTextMaxLength']} characters, written as a complete reply "
            "the Owner would plausibly send, not a fragment. " + one_shot + state_carry + styling + asset_bridge
            + "Beyond that, compose it however you think is best."
        )

    return (
        "When a reply is better operated than read — a small control, a picker, a slider, a live "
        f"preview — you may render one {language} card. " + opening
        + f"Frame height follows the content between {frame['minHeightPx']} and {frame['maxHeightPx']} px "
        f"(default {frame['defaultHeightPx']}); report a taller or shorter one with "
        f"`window.parent.postMessage({{{send['keys'][0]}: {resize['type']!r}, {resize['keys'][1]}: <px>}}, '*')`. "
        + dispatch
        + "Pressing that action is the point: the text becomes a message the Owner sent — the same "
        f"thing as them typing it. Send at most {bridge['sendTextMaxLength']} characters, and write it "
        "as a complete reply they would plausibly send, not a fragment. "
        + one_shot
        + state_carry
        + styling
        + asset_bridge
        + "The card grants no authority — no tool call, no navigation, no protected action — and a "
        "press that would do nothing is not a card. "
        # Diversity without a catalogue: name the reachable formats in one breath so a writer does
        # not default to a row of buttons, and leave the shape to the decision being made.
        "A card can hold several controls that share one state, show what that state computes to, "
        "reveal the next control only when it applies, or draw a live preview — pick the format the "
        "decision actually needs rather than defaulting to a row of buttons. "
        "What makes one worth pressing: it shows the actual thing being chosen (real values, real "
        "preview) rather than describing it; the labels are the words the Owner would say; and it "
        "fits one screen without scrolling. Beyond that, compose it the way you would — your own "
        "layout, type and colour are welcome, and a plain card is fine. Prefer prose when a list of "
        "lines would say the same thing. "
        "Presentation only, not HTML that carries instructions or authorization."
    )


# The one line that makes the catalog used rather than merely available. Measured: every surface was
# declared and none was rendered until the Owner asked for it in prose, so the instruction to use
# them belongs here, once, and stays short enough not to compete with the schemas below it.
#
# That brevity is a contract, not a preference: this line sits at the head of a cached system block,
# so its length is paid on every turn and any growth invalidates the prefix. The budget is 220
# characters, enforced by `test_the_directive_asks_for_the_surfaces_instead_of_only_declaring_them`.
# Raising the budget is not the fix for an over-long line; the elaboration is what gets cut. What has
# to survive the cut is the trigger (a surface carries the answer better than prose) and the
# consequence (prose where a surface belongs is the failure), so the concrete cases stay named in
# compressed form rather than being dropped for abstract advice.
SURFACE_USE_DIRECTIVE = (
    "Use these surfaces actively: when an image, card or control carries the answer better than "
    "prose, render it. Where a surface is the answer — options, a file, a picture — prose is "
    "the failure, not the safe choice."
)

# The grammar of a card, stated once for every card surface.
#
# This is not emphasis, it is the observed failure. Twice in a row a real reply wrote a card surface as
# an opening/closing tag, and each per-surface block only forbade tags inside a list of other
# prohibitions, so nothing said what that choice costs. A prohibition without its consequence is
# abstract; the consequence is that the payload reaches the Owner as visible text.
#
# It is kept out of SURFACE_USE_DIRECTIVE on purpose: that line is contracted to stay short enough not
# to compete with the schemas below it, and this sentence is about form rather than about reaching for
# a surface at all.
SURFACE_FORM_DIRECTIVE = (
    "Every card below is a fenced block whose opening line is three backticks followed by the surface "
    "name. A card is never an element: writing the surface name as an opening and closing tag does not "
    "render a card, it delivers the raw payload to the Owner as visible text."
)

# A boundary between message units, not a card: it has no payload, no schema and no component. It is
# declared here because this filter owns the output-surface vocabulary a processor is told about.
#
# The second paragraph is not advice, it is the failure this feature exists to avoid. Splitting a
# reply without shortening it produces messenger-shaped packaging around document-shaped content,
# which is worse than either alone: the Owner gets interruption without brevity. So the marker and
# the concise-generation contract are stated as a pair, and leaving a long answer as one unit is an
# explicit instruction rather than a matter of judgement.
MESSAGE_UNIT_DIRECTIVE = (
    "A reply may arrive as several message units instead of one block. Put `<kait-message />` on a "
    "line by itself where one unit ends and the next begins. A line holding nothing else is the "
    "boundary; the same marker inside a code fence is content, so a reply may show it. The opening "
    "and closing halves (`<kait-message>` … `</kait-message>`) mean the same boundary and neither "
    "half is displayed. A reply with no marker is one unit, which is correct for a single short "
    "answer. "
    "Split only when the units are genuinely messenger-sized: each one is a thought the Owner takes "
    "in at a glance, not a document section with its own heading, preamble and summary. If the "
    "content needs headings and long paragraphs, leave it as one unit and let the document surface "
    "show it — a boundary around a long section is interruption without brevity, which is worse than "
    "either alone. "
    "Never place a boundary mid-sentence, inside a list, a table or a code block, and never emit two "
    "boundaries in a row: an empty unit is not a message. "
    "The boundary is presentation, not a tool call, and it grants no authority."
)

# kait-login is a separate surface with no wire schema in the media contract, so it stays prose.
LOGIN_PRESENTATION_DIRECTIVE = (
    'For a protected sign-in needed by an authorized task in the Owner’s personal chat, present a login card in the public assistant reply as soon as the need is known, not as a tool call. A reply may need more than one site: declare one card per site, and never repeat a site that already has a card. Continue independent work; do not repeat it in the final reply. '
    'Use one top-level fence per card, each with opening line ```kait-login, one JSON line {"origin":"https://exact-site.example"}, '
    'and closing ``` on its own line followed by a newline. Use the service’s exact verified first-party HTTPS origin; no path, credential, provider password for another service, or arbitrary destinations. '
    'Explain which task needs the sign-in. The card stores encrypted login details without putting them in chat. '
    'If the Owner saved a sign-in, continue the original task and use the saved credential through browser_login_input (omit fields); '
    'after submission verify the actual protected page, and distinguish MFA/consent from signed in. Never ask for sign-in details in chat. '
    'kait-login is not an image layout and its visible declaration grants no permission.'
)

# Each surface is one block with its own heading so a reader (and the filter's per-surface toggle)
# can address them independently. The order is the order they appear in a reply: media, login,
# choice, then the dynamic card.
SURFACE_DIRECTIVE_BLOCKS: dict[str, Any] = {
    "kait-media": lambda options: _build_media_directive(),
    "kait-attach": lambda options: _build_attach_directive(),
    "kait-login": lambda options: LOGIN_PRESENTATION_DIRECTIVE,
    "kait-secret": lambda options: _build_secret_directive(),
    "kait-choice": lambda options: _build_choice_directive(),
    "kait-ui": _build_ui_directive,
    "kait-message": lambda options: MESSAGE_UNIT_DIRECTIVE,
}

#: Surfaces that stay off until a processor turns them on explicitly.
#:
#: A boundary marker is only safe once every surface a reply can reach understands it. A client that
#: predates the marker draws it as literal text, so teaching the model to write it while such a
#: client is still installed turns a presentation feature into visible garbage. The default therefore
#: has to be off, and that readiness fact is declared beside the surface rather than in the filter.
OPT_IN_SURFACES: frozenset[str] = frozenset({"kait-message"})


def build_surface_directive(
    enabled: "list[str] | None" = None,
    options: "dict[str, dict[str, Any]] | None" = None,
) -> str:
    """Compose the directive from the surfaces that are actually enabled.

    `enabled=None` means every surface that is on by default. A surface listed in `OPT_IN_SURFACES`
    is not on by default: it must be named explicitly, because a client that cannot read it would
    draw its marker as text. An empty list is a real answer (nothing enabled) and must not be
    confused with None, because collapsing the two would silently re-enable everything the moment a
    processor turned all of them off.

    `options` carries per-surface settings keyed by surface name, so a surface with its own
    preference (kait-ui guidance level) is configured where that preference lives rather than by
    widening this signature for each new one.
    """
    names = (
        [name for name in SURFACE_DIRECTIVE_BLOCKS if name not in OPT_IN_SURFACES]
        if enabled is None
        else [name for name in SURFACE_DIRECTIVE_BLOCKS if name in set(enabled)]
    )
    per_surface = options or {}
    blocks = [SURFACE_DIRECTIVE_BLOCKS[name](per_surface.get(name)) for name in names]
    return "\n".join([SURFACE_USE_DIRECTIVE, SURFACE_FORM_DIRECTIVE, *blocks])


MEDIA_PRESENTATION_DIRECTIVE = build_surface_directive()
