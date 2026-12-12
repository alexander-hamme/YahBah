"""Read-back of what a custom dropdown shows (READ_VALUES_JS in agent/fill.py): its caption (label, legend, whatever
aria-labelledby / aria-describedby name) is not part of the value, so a long label cannot push the chosen option out
of the slice. Live run 6b683492 (Greenhouse): the pay-range question's ~340 character label hid the chosen "Yes",
the read-back reported a mismatch for a correct page, and that phantom problem sent the fix agent to remove the résumé."""
import pytest

from harness.browser import load
from harness.forms import context_for
from yahbah.agent.boards import GENERIC
from yahbah.agent.fill import capture_empty_values, fill_form, problems_for, read_values, value_ok
from yahbah.agent.tools import get_form_schema, run_js

pytestmark = pytest.mark.browser

LONG_LABEL = ("The national pay range for this role is $129,000 - $164,500 CAD. We prioritize transparency and "
              "fair compensation, and this range reflects what we expect to offer for the role across our locations. "
              "Final offers depend on skills, experience and the outcome of the interview process, and may fall outside "
              "this range. Do you understand and accept that the pay range is discussed again during the interview process?")

# A React-select-shaped widget: the caption is a sibling <label> (aria-labelledby), the empty display is a
# placeholder named by aria-describedby, the menu exists only while open, a live region announces the choice.
PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Apply</title></head><body><main>
<form id="application" novalidate>
  <div><label for="first">First name *</label> <input id="first" required></div>
  <div class="field">
    <label id="pay-label" for="pay">__LABEL__*</label>
    <div class="select">
      <div id="pay-placeholder">Select...</div>
      <div id="pay-value" hidden></div>
      <div id="pay-live" aria-live="polite" role="status"></div>
      <input id="pay" role="combobox" aria-labelledby="pay-label" aria-describedby="pay-placeholder"
             aria-expanded="false" aria-autocomplete="list" aria-controls="pay-list" required>
    </div>
  </div>
  <p><button type="submit">Submit application</button></p>
</form></main>
<script>
const input = document.getElementById('pay'), box = input.parentElement;
const open = () => {
  if (document.getElementById('pay-list')) return;
  const list = document.createElement('div');
  list.id = 'pay-list'; list.setAttribute('role', 'listbox');
  for (const text of ['Yes', 'No']) {
    const opt = document.createElement('div');
    opt.setAttribute('role', 'option'); opt.textContent = text; opt.style.padding = '6px';
    opt.addEventListener('click', () => choose(text));
    list.append(opt);
  }
  box.append(list);
  input.setAttribute('aria-expanded', 'true');
};
const close = () => { document.getElementById('pay-list')?.remove(); input.setAttribute('aria-expanded', 'false'); };
const choose = (text) => {
  document.getElementById('pay-placeholder')?.remove();
  const value = document.getElementById('pay-value');
  value.textContent = text; value.hidden = false;
  document.getElementById('pay-live').textContent = 'option ' + text + ', selected.';
  input.value = ''; close();
};
input.addEventListener('focus', open);
input.addEventListener('click', open);
input.addEventListener('keydown', (e) => { if (e.key === 'ArrowDown') open(); if (e.key === 'Escape') close(); });
input.addEventListener('blur', () => setTimeout(close, 150));
</script></body></html>""".replace("__LABEL__", LONG_LABEL)


async def test_a_chosen_option_is_read_back_whatever_the_length_of_the_label(browser, pages) -> None:
    assert len(LONG_LABEL) > 320
    await load(browser, pages.write("long_label.html", PAGE))
    schema = await get_form_schema(browser)
    await capture_empty_values(browser, schema)  # as discovery does, before anything is filled
    pay = next(f for f in schema if f["type"] == "combobox")

    ctx = context_for(schema, {"First name": "Jane", pay["label"]: "Yes"})
    problems = await fill_form(browser, GENERIC, ctx)
    assert problems == []

    values = await read_values(browser, list(ctx.fields))
    assert values[pay["key"]]["value"] == "Yes"  # not the label, not the announcement
    assert value_ok(ctx.fields[pay["key"]], ctx.written[pay["key"]], values[pay["key"]])
    assert problems_for(ctx, values, []) == []
    assert pay["empty_value"] == ""  # the caption (and the placeholder it names) is not what the widget shows


async def test_an_untouched_long_label_dropdown_is_still_empty(browser, pages) -> None:
    await load(browser, pages.write("long_label_untouched.html", PAGE))
    schema = await get_form_schema(browser)
    await capture_empty_values(browser, schema)
    pay = next(f for f in schema if f["type"] == "combobox")
    ctx = context_for(schema, {})
    ctx.written[pay["key"]] = "Yes"  # claimed, but the page never got it

    values = await read_values(browser, [pay["key"]])
    assert not value_ok(ctx.fields[pay["key"]], "Yes", values[pay["key"]])
    assert len([p for p in problems_for(ctx, values, []) if p.startswith(f"[{pay['key']}]")]) == 1


async def test_search_text_typed_into_a_dropdown_is_not_its_value(browser, pages) -> None:
    """A list widget's input holds the search text until an option is chosen: never a committed answer."""
    await load(browser, pages.write("long_label_typed.html", PAGE))
    schema = await get_form_schema(browser)
    await capture_empty_values(browser, schema)
    pay = next(f for f in schema if f["type"] == "combobox")
    ctx = context_for(schema, {})
    ctx.written[pay["key"]] = "Yes"
    await run_js(browser, "(() => { const i = document.getElementById('pay'); i.focus(); i.value = 'Yes'; })()")

    values = await read_values(browser, [pay["key"]])
    assert values[pay["key"]]["value"] == ""
    assert not value_ok(ctx.fields[pay["key"]], "Yes", values[pay["key"]])
