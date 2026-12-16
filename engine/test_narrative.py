"""Turn prose contracts, projection and per-payment snapshots."""

import unittest
from copy import deepcopy
from unittest.mock import patch

from jsonschema import Draft202012Validator
from pydantic import ValidationError

import narrative
from contracts import default_rules

RULES = default_rules()


def turn(body, payments=None):
    return {'input': '结账。', 'minutes': 1, 'narration': body, 'payments': payments or [], 'changes': {}}


def event(index):
    return {'type': 'narrative.Event', 'payment': index}


def scene(body, payments=None):
    return {'turn': turn(body, payments), 'controlled_id': 'keeper', 'world_id': 'fantasy',
            'characters': {'keeper': {'profile': {'identity': {'name': '店主'}}, 'cash': 900},
                           'guest': {'profile': {'identity': {'name': '小林'}}, 'cash': 4321}}}


class NarrationTest(unittest.TestCase):
    def test_strings_and_record_only_fields(self):
        text = ' \n**原文**\n\n  继续。  '
        self.assertEqual(RULES.turn.model_validate(turn(text)).narration, text)
        self.assertEqual(narrative.plain(text), text)
        for style in ('novel', 'script', 'dialogue'):
            self.assertEqual(narrative.render(scene(text), style), text)
        self.assertEqual(RULES.record.model_validate(turn('')).narration, '')
        narrative.validate(dict(scene(''), step=0))
        with self.assertRaises(ValueError):
            narrative.validate(dict(scene(''), step=1))
        self.assertEqual(RULES.record.model_validate(turn(text)).narrative_blocks, {})
        with self.assertRaises(ValidationError):
            RULES.turn.model_validate(dict(turn(text), narrative_blocks={'story.Note': 'bold'}))
        self.assertEqual(RULES.record.model_validate(turn(text)).payment_balances, [])
        with self.assertRaises(ValidationError):
            RULES.record.model_validate(turn('  '))
        with self.assertRaises(ValidationError):
            RULES.turn.model_validate(dict(turn(text), payment_balances=[]))
        for bad in ([False], ['1'], [-1], None):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                RULES.record.model_validate(dict(turn(text), payment_balances=bad))

    def test_strict_blocks_and_schema(self):
        schema = Draft202012Validator(RULES.schema('turn'))
        for bad in ('', ' \t', [], None, [1], ['字'], [{}], [{'type': 'narrative.Dialogue', 'text': '话'}],
                    [{'type': 'narrative.Thought', 'speaker': None, 'text': '话'}],
                    [{'type': 'narrative.Paragraph', 'text': ' '}], [{'type': 'narrative.Sound', 'text': 3}],
                    [{'type': 'narrative.SceneBreak', 'text': '多余'}], [{'type': 'narrative.Event', 'text': '伪造'}],
                    [event(True)], [event(-1)], [event('0')], [dict(event(0), amount=1)],
                    [{'type': 'narrative.Unknown', 'text': '字'}], [{'type': 'Note', 'text': '字'}],
                    [{'type': 'a.b.c', 'text': '字'}], [{'type': 'a.Note', 'text': '字', 'payment': 1}]):
            with self.subTest(body=bad):
                with self.assertRaises(ValidationError):
                    RULES.turn.model_validate(turn(bad))
                self.assertFalse(schema.is_valid(turn(bad)))
        for bad in ([event(0.0)], (event(0),), b'text'):
            with self.subTest(body=bad), self.assertRaises(ValidationError):
                RULES.turn.model_validate(turn(bad))

    def test_builtin_styles_and_plain_text(self):
        body = [{'type': 'narrative.Heading', 'text': '清晨'}, {'type': 'narrative.Paragraph', 'text': '起雾了。'},
                {'type': 'narrative.Sound', 'text': '叮'}, {'type': 'narrative.Action', 'text': '推门'},
                {'type': 'narrative.Dialogue', 'speaker': 'guest', 'text': '早。'},
                {'type': 'narrative.Thought', 'text': '还好。'}, {'type': 'narrative.SceneBreak'},
                {'type': 'narrative.Message', 'speaker': 'keeper', 'text': '到了。'},
                {'type': 'narrative.Letter', 'text': '来信\n落款'}]
        Draft202012Validator(RULES.schema('turn')).validate(turn(body))
        self.assertEqual(RULES.turn.model_validate(turn(body)).model_dump(mode='json')['narration'], body)
        self.assertEqual(narrative.plain(body), '清晨\n起雾了。\n叮\n推门\n早。\n还好。\n到了。\n来信\n落款')
        state = scene(body)
        novel = narrative.render(state, 'novel')
        for fragment in ('### 清晨', '**叮**', '小林：“早。”', '*还好。*', '---', '> 店主：到了。', '> 来信\n> 落款'):
            self.assertIn(fragment, novel)
        script = narrative.render(state, 'script')
        self.assertIn('（推门）', script)
        self.assertIn('**小林**：早。', script)
        self.assertIn('> **小林**：早。', narrative.render(state, 'dialogue'))
        with self.assertRaises(ValueError):
            narrative.render(state, 'unknown')

    def test_translation(self):
        body = [{'type': 'narrative.Dialogue', 'speaker': 'keeper', 'language': 'ru',
                 'text': 'Привет.', 'translation': '你好。'}]
        self.assertEqual(narrative.plain(body), 'Привет.\n你好。')
        self.assertIn('“Привет.”（你好。）', narrative.render(scene(body), 'novel'))

    def test_utterance_uses_dialogue_layout_and_escapes_once(self):
        data = scene([{'type': 'narrative.Utterance', 'action': 'line'}])
        heard = dict(precision='clear', display_speaker='guest', words='看 *这里*。')
        narrative.resolve_utterances(data, {'line': {'keeper': heard}})
        narrative.settle(data)
        self.assertEqual(narrative.render(data, 'novel'), r'小林：“看 \*这里\*。”')
        self.assertEqual(narrative.render(data, 'script'), r'**小林**：看 \*这里\*。')
        self.assertEqual(narrative.render(data, 'dialogue'), r'> **小林**：看 \*这里\*。')

    def test_speakers_are_instances(self):
        for kind in ('Dialogue', 'Thought', 'Message', 'Letter'):
            body = [{'type': 'narrative.' + kind, 'speaker': 'unknown', 'text': '你好。'}]
            state = scene(body)
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, '发言者'):
                narrative.settle(state)
            with self.assertRaisesRegex(ValueError, '发言者'):
                RULES.record.model_validate(state['turn'], context=state)

    def test_custom_declarations_pinned_at_settlement(self):
        body = [{'type': 'demo.Note', 'text': '一\n二'}]
        state = scene(body)
        for blocks in ({}, {'Note': 'plain'}, {'demo.Note': 'html'}, {'demo.Note': 'plain', 'narrative.Event': 'plain'}):
            with self.subTest(blocks=blocks), self.assertRaises(ValueError):
                narrative.settle(state, blocks)
            state['turn']['narrative_blocks'] = blocks
            with self.assertRaises(ValueError):
                narrative.render(state, 'novel')
        for mode, expected in [('bold', '**一\n二**'), ('italic', '*一\n二*'), ('quote', '> 一\n> 二'), ('plain', '一\n二')]:
            formats = {'demo.Note': mode, 'demo.Other': 'plain'}
            narrative.settle(state, formats)
            formats.clear()
            self.assertEqual(state['turn']['narrative_blocks'], {'demo.Note': mode})
            self.assertEqual(narrative.render(state, 'novel'), expected)
        state['turn']['narrative_blocks']['demo.Other'] = 'plain'
        with self.assertRaisesRegex(ValueError, '契约'):
            narrative.validate(state)


class PaymentEventTest(unittest.TestCase):
    def setUp(self):
        self.payments = [{'from': 'keeper', 'to': 'external', 'amount': 100, 'reason': '进货'},
                         {'from': 'external', 'to': 'guest', 'amount': 85, 'reason': '私人交易'},
                         {'from': 'guest', 'to': 'keeper', 'amount': 60, 'reason': '茶钱'},
                         {'from': 'keeper', 'to': 'guest', 'amount': 10, 'reason': '找零'}]

    def test_no_wallet_does_not_create_balance_or_expose_other_payments(self):
        for payments in ([], self.payments[1:2]):
            state = scene('潮水上涨。', payments)
            del state['characters']['keeper']['cash']
            narrative.settle(state)
            self.assertEqual(state['turn']['payment_balances'], [None] * len(payments))
            self.assertEqual(narrative.render(state, 'novel'), '潮水上涨。')
            self.assertNotIn('cash', state['characters']['keeper'])
        state['turn'] = turn('结账。', self.payments[:1])
        with self.assertRaisesRegex(ValueError, '资金'):
            narrative.settle(state)
        state['turn'].update(narration=[event(0)], payment_balances=[0])
        with self.assertRaisesRegex(ValueError, '资金'):
            narrative.render(state, 'novel')

    def test_payment_without_currency_label(self):
        state = scene([event(0)], self.payments[:1])
        state['characters']['keeper']['cash'] = 0
        narrative.settle(state)
        with patch('setting.world') as world:
            world.return_value.currency = None
            self.assertEqual(narrative.render(state, 'novel'), '> **支出 100** · 进货 · 余额 0')

    def test_balances_use_payment_order_not_block_order(self):
        body = [event(2), {'type': 'narrative.Paragraph', 'text': '收好。'}, event(0)]
        state = scene(body, self.payments)
        original = deepcopy(state)
        narrative.settle(state)
        self.assertEqual(state['turn']['payment_balances'], [850, None, 910, 900])
        self.assertEqual(state['characters'], original['characters'])
        self.assertEqual(state['turn']['payments'], original['turn']['payments'])
        self.assertEqual(narrative.plain(body), '收好。')
        state['characters']['keeper']['cash'] = 9999
        result = narrative.render(state, 'novel')
        self.assertIn('收入 60 金币** · 茶钱 · 余额 910 金币', result)
        self.assertIn('支出 100 金币** · 进货 · 余额 850 金币', result)
        for missing in ('私人交易', '找零', '4,321', '9,999'):
            self.assertNotIn(missing, result)
        self.assertEqual(RULES.record.model_validate(state['turn']).payment_balances, [850, None, 910, 900])

    def test_unsettled_or_unauthorized_event(self):
        for index in (1, 4):
            state = scene([event(index)], self.payments)
            with self.subTest(index=index), self.assertRaises(ValueError):
                narrative.settle(state)
            self.assertNotIn('payment_balances', state['turn'])
            with self.assertRaises(ValueError):
                narrative.validate(state)
            with self.assertRaises(ValueError):
                narrative.render(state, 'script')
        state = scene([event(0)], self.payments)
        with self.assertRaisesRegex(ValueError, '结算余额'):
            narrative.render(state, 'script')
        for balances in ([], [850], [None, None, 910, 900], [True, None, 910, 900]):
            state['turn']['payment_balances'] = balances
            with self.subTest(balances=balances), self.assertRaisesRegex(ValueError, '结算余额'):
                narrative.validate(state)

    def test_payment_metadata_stays_inline(self):
        self.payments[0]['reason'] = '茶钱\n**改写**'
        state = scene([event(0)], self.payments)
        narrative.settle(state)
        text = narrative.render(state, 'script')
        self.assertIn(r'茶钱 \*\*改写\*\*', text)
        self.assertNotIn('\n', text)

    def test_timeline_keeps_blocks_and_summarizes_only_text(self):
        import state
        from native_db import temporary
        import timeline

        db = temporary()
        self.addCleanup(db.close)
        timeline.schema(db)
        root = state.initial(seed=1)
        timeline.start(db, root)
        who = root['controlled_id']
        text = '一杯热茶。' * 80
        body = [event(0), {'type': 'narrative.Paragraph', 'text': text}]
        payment = {'from': 'external', 'to': who, 'amount': 5, 'reason': '退款'}
        node = timeline.play(db, turn(body, [payment]))
        saved = timeline.load(db, node)['turn']
        self.assertEqual(saved['narration'], body)
        self.assertEqual(saved['payment_balances'], [root['characters'][who]['cash'] + 5])
        self.assertEqual(timeline.summary(db, node)['turn']['narration'], text[:256])
        with self.assertRaises(ValueError):
            timeline.play(db, turn([event(0)]))
        self.assertEqual(timeline.active(db)[1], node)
