"""The freight picker only exists once 使用物流配送 is checked.

Live-page evidence (catId=202030601, store tb905764): the whole
``child-block logis-block`` ancestor chain of the template combobox is
0x0 with overflow:hidden while the 使用物流配送 checkbox is unchecked,
and ``formValues.tbExtractWay`` is ``{"template": null}``. Checking the
box expands the block; only then can the combobox be clicked.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.taobao_publish import warehouse

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


class _LogisticsPage:
    """Mirrors the observed DOM: checkbox gates the combobox's size."""

    def __init__(self, *, checked=False, check_works=True):
        self.checked = checked
        self.check_works = check_works
        self.clicks = []
        self.js_clicks = []

    async def evaluate(self, script, arg=None):
        if '使用物流配送' in script and 'input' in script:
            # ensure_logistics_checkbox's read+click script; only a real
            # click on an unchecked box counts as a mutation.
            if '.click()' in script and not self.checked:
                self.js_clicks.append('logistics')
                if self.check_works:
                    self.checked = True
            return {'found': True, 'checked': self.checked}
        raise AssertionError(f'unexpected script: {script[:80]}')

    async def wait_for_function(self, script, *, timeout):
        if 'getBoundingClientRect' in script and 'tbExtractWay' in script:
            if not self.checked:
                raise TimeoutError('combobox still 0x0')
            return True
        raise AssertionError(f'unexpected wait: {script[:80]}')


async def test_unchecked_logistics_is_checked_before_picker_click():
    page = _LogisticsPage(checked=False)
    await warehouse.ensure_logistics_checkbox(page)
    assert page.checked is True
    assert page.js_clicks == ['logistics']


async def test_already_checked_logistics_is_not_clicked_again():
    page = _LogisticsPage(checked=True)
    await warehouse.ensure_logistics_checkbox(page)
    assert page.js_clicks == []


async def test_check_that_never_expands_the_block_raises_check_error():
    page = _LogisticsPage(checked=False, check_works=False)
    with pytest.raises(warehouse.CheckError, match='物流配送'):
        await warehouse.ensure_logistics_checkbox(page)


class _AreaPage:
    """Live page (catId=202030601): both 发货地 radios start unchecked and
    formValues.shippingArea is null. Clicking 大陆及港澳台 makes the page
    commit the seller's default origin."""

    def __init__(self, *, checked=False, commits=True):
        self.checked = checked
        self.commits = commits
        self.clicks = 0
        default = {
            'type': '1',
            'value': {'text': '示例市', 'value': '100100'},
            'warehouseTemplateId': None,
            'warehouseType': None,
        }
        self.live = default if checked else None
        self._default = default

    def locator(self, selector):
        assert selector == (
            '#sell-field-shippingArea label:has-text("大陆及港澳台") input'
        )

        async def evaluate(js):
            assert js == 'e => e.click()'
            self.clicks += 1
            self.checked = True
            if self.commits:
                self.live = dict(self._default)

        return SimpleNamespace(evaluate=evaluate)

    async def evaluate(self, script, arg=None):
        if arg == 'shippingArea':
            # Live page: before the radio is clicked the component's props
            # carry no ``value`` key at all, so READ_LIVE_FIELD_JS reports
            # found=False even though the field is on the page.
            if self.live is None:
                return {'found': False}
            return {'found': True, 'value': dict(self.live), 'dataSource': None}
        if 'sell-field-shippingArea' in script:
            return True
        raise AssertionError(f'unexpected script: {script[:80]}')


async def test_empty_shipping_area_uses_the_page_default_origin():
    page = _AreaPage()
    value = await warehouse.ensure_shipping_area(page)
    assert page.clicks == 1
    assert value == {
        'type': '1',
        'value': {'text': '示例市', 'value': '100100'},
        'warehouseTemplateId': None,
        'warehouseType': None,
    }


async def test_already_set_shipping_area_is_not_clicked():
    page = _AreaPage(checked=True)
    value = await warehouse.ensure_shipping_area(page)
    assert page.clicks == 0
    assert value['value']['value'] == '100100'


async def test_radio_that_commits_no_origin_raises_instead_of_inventing():
    page = _AreaPage(commits=False)
    with pytest.raises(warehouse.CheckError, match='发货地'):
        await warehouse.ensure_shipping_area(page)


async def test_page_without_shipping_area_field_is_a_noop():
    class NoArea:
        async def evaluate(self, script, arg=None):
            if 'sell-field-shippingArea' in script:
                return False
            return {'found': False}

        def locator(self, _selector):
            raise AssertionError('must not click a 发货地 that is not on the page')

    assert await warehouse.ensure_shipping_area(NoArea()) is None


async def test_missing_checkbox_on_non_logistics_category_is_a_noop():
    class NoBox:
        async def evaluate(self, script, arg=None):
            return {'found': False}

        async def wait_for_function(self, script, *, timeout):
            raise AssertionError('must not wait when the box is absent')

    await warehouse.ensure_logistics_checkbox(NoBox())
