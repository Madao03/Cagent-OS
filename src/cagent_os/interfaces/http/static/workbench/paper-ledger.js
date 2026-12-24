'use strict';

// The notebook provides the MU card and owns the write/refresh lifecycle.
// This form only records quantities typed by the user. It never requests a quote.
const paperLedger = (() => {
  function lockReason(card) {
    if (card.review) return '判断卡已复盘';
    if (card.decision === 'abandon') return '该计划已放弃';
    return detail?.status === 'cancelled' ? '研究事项已停止' : '';
  }
  const quantity = (value, limit) => {
    const n = Number(value);
    if (!/^[0-9]+$/.test(value) || !Number.isSafeInteger(n) || n < 1 || n > limit) {
      throw Error('请输入 1 至 ' + limit + ' 之间的整数股数。');
    }
    return n;
  };

  function totals(plan) {
    const fields = [['计划', plan.planned], ['已成交', plan.filled],
      ['已取消', plan.cancelled], ['剩余', plan.remaining]];
    return '<dl class="paper-totals">' + fields.map(([label, value]) =>
      '<div><dt>' + label + '</dt><dd>' + e(value) + '</dd></div>'
    ).join('') + '</dl><small class="paper-average">模拟成交均价　' +
      (plan.average_price == null ? '暂无成交' : e(plan.average_price) + ' 美元 / 股') + '</small>';
  }

  function summary(card, plan) {
    if (plan && plan.card_id !== card.id) return '';
    if (!plan && lockReason(card)) return '';
    const done = plan?.remaining === 0;
    const label = done ? '查看模拟记录' : '模拟执行';
    return '<section class="paper-ledger"><div class="paper-heading">' +
      '<small>MU · 模拟买入' + (plan ? '（股）' : ' · 未建计划') + '</small>' +
      askButton('book-paper', label, '', 'link', attr('id', card.id)) + '</div>' +
      (plan ? totals(plan) : '') + '</section>';
  }

  function fills(plan) {
    if (!plan.fills.length) return '';
    return '<details class="paper-fills"><summary>模拟成交明细 · ' + plan.fills.length +
      ' 笔</summary><ol>' + plan.fills.map(fill =>
        '<li><span>' + e(fill.ref) + '<small>' + e(fmt(fill.at)) + '</small></span><span>' +
        e(fill.quantity) + ' 股 × ' + e(fill.price) + ' 美元</span></li>'
      ).join('') + '</ol></details>';
  }

  function open(card, plan, save) {
    if (plan && plan.card_id !== card.id) throw Error('判断卡与模拟计划不符，请刷新。');
    const title = 'MU 模拟执行 · 判断卡 #' + card.id;
    const intro = '<p class="tip">仅记录本地模拟数据，不会发送订单。' +
      (plan ? '' : '例如计划 10 股，先记录成交 4 股，再取消剩余 6 股。') + '</p>';
    const base = {card_id: card.id};
    const lock = lockReason(card);
    if (!plan) {
      if (lock) throw Error(lock + '，不能新建模拟计划。');
      modal(title, intro + field('模拟计划数量（股）', 'planned', 10, 'text',
        'required inputmode="numeric" autocomplete="off"') +
        '<small>可填 1 至 1,000,000 股。保存后可分批登记成交或取消。</small>',
      '保存模拟计划', async data => {
        await save({...base, action: 'plan', planned: quantity(data.planned, 1000000)});
      });
      return;
    }

    const history = intro + totals(plan) + fills(plan);
    if (plan.remaining === 0) {
      modal(title, history + '<p class="tip">这份模拟计划已全部处理。</p>', '', null);
      return;
    }

    const selector = '<label>本次记录<select name="action">' +
      (lock ? '' : '<option value="fill">模拟成交</option>') +
      '<option value="cancel">取消未成交数量</option></select></label>';
    const qty = field('本次数量（股）', 'quantity', '', 'text',
      'required inputmode="numeric" autocomplete="off"');
    const fillFields = lock ? '<small>' + lock + '，只能取消剩余计划。</small>' :
      '<div class="paper-fill-fields">' +
      field('模拟成交价（美元 / 股）', 'price', '', 'text',
        'required inputmode="decimal" autocomplete="off" placeholder="如 105.25"') +
      field('本笔编号', 'ref', '', 'text',
        'required autocomplete="off" placeholder="如 MU-01，每笔使用不同编号"') + '</div>';
    modal(title, history + duo(selector, qty) + fillFields, '保存模拟记录', async data => {
      const count = quantity(data.quantity, plan.remaining);
      if (data.action === 'cancel') {
        await save({...base, action: 'cancel', quantity: count});
        return;
      }
      if (lock || data.action !== 'fill') throw Error('当前判断卡不允许登记模拟成交。');
      const price = data.price.trim(), ref = data.ref.trim();
      if (!/^(0|[1-9][0-9]{0,8})(\.[0-9]{1,6})?$/.test(price) || Number(price) <= 0) {
        throw Error('成交价须为正数，整数部分最多 9 位，小数部分最多 6 位。');
      }
      if (!ref || Array.from(ref).length > 96) throw Error('请填写 1 至 96 个字符的本笔编号。');
      await save({...base, action: 'fill', quantity: count, ref, price});
    });

    const select = dlg.querySelector('[name="action"]');
    const input = dlg.querySelector('[name="quantity"]');
    const extra = dlg.querySelector('.paper-fill-fields');
    const drafts = {fill: plan.remaining === 10 ? '4' : '', cancel: String(plan.remaining)};
    let active;
    function switchAction() {
      if (active) drafts[active] = input.value;
      active = select.value;
      input.value = drafts[active];
      if (extra) {
        extra.hidden = active !== 'fill';
        for (const control of extra.querySelectorAll('input')) control.disabled = extra.hidden;
      }
      dlg.querySelector('.warning').textContent = '';
      dlg.querySelector('[type="submit"]').textContent =
        active === 'fill' ? '记录模拟成交' : '确认取消数量';
    }
    select.addEventListener('change', switchAction);
    switchAction();
  }

  return Object.freeze({summary, open});
})();
