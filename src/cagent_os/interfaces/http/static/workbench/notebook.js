'use strict';

// Personal evidence is rendered only inside the selected, authenticated lab task.
// The normal desk and the independent view never request the notebook.
const researchBook = (() => {
  const root = document.getElementById('research-book');
  const decisions = {wait:'等待',maintain:'维持',revise:'修订',abandon:'放弃'};
  const outcomes = {unclear:'证据不足',supported:'假设得到支持',rejected:'假设被推翻'};
  const priorities = {A:'A 精读',B:'B 速读',C:'C 只记台账'};
  const impacts = {review:'需要复核',gap:'待补证',quiet:'静默收藏'};
  const questions = {guidance:'非 GAAP 毛利率指引',actual:'实际毛利率',risk:'风险原文',search:'按关键词查找'};
  const dateUTC = () => new Date().toISOString().slice(0,10);
  const area = (name,title,placeholder='',value='',limit=2000) =>
    '<label>' + title + '<textarea name="' + name + '" maxlength="' + limit + '" required placeholder="' +
    e(placeholder) + '">' + e(value) + '</textarea></label>';
  const menu = (key,label,options,value) => '<label>' + label + '<select name="' + key + '">' +
    Object.entries(options).map(([k,v])=>'<option value="' + k + '"' + (k === value ? ' selected' : '') +
    '>' + e(v) + '</option>').join('') + '</select></label>';
  let task, state, paper, answer = '', question = '';
  const path = () => '/notebook/' + encodeURIComponent(task.task_id);
  const ledgerPath = () => '/paper/' + encodeURIComponent(task.task_id);

  function reset() {
    root.hidden = true;
    root.replaceChildren();
    state = paper = task = null;
    answer = question = '';
  }

  async function show(item) {
    reset();
    task = item;
    root.hidden = false;
    root.innerHTML = '<p role="status">正在读取本事项的个人资料…</p>';
    try {
      state = await req(path());
      if (task.instrument === 'NASDAQ:MU') paper = await req(ledgerPath());
      render();
    } catch (err) {
      root.innerHTML = '<p class="note">暂时无法打开个人资料，请刷新后重试。</p>';
      throw err;
    }
  }

  function sourceLabel(source) {
    return '#' + source.id + '　' + e(source.title) + ' · v' + source.revision;
  }

  function sourceRow(source) {
    const newer = state.sources.some(other => other.locator === source.locator && other.revision > source.revision);
    return '<details class="source-row" id="source-' + source.id + '"><summary>' +
      sourceLabel(source) + (newer ? ' · 历史版本' : '') + '<small>' + priorities[source.grade] + ' · ' +
      impacts[source.impact] + '　' + fmt(source.at) + '</small></summary><p>' + e(source.locator) + '</p>' +
      '<blockquote>' + e(source.text) + '</blockquote><p>' + e(source.reason) + '</p>' +
      (newer ? '' : askButton('book-correct','录入更正','edit','link',attr('id',source.id))) + '</details>';
  }

  function citationButton(id) {
    if (String(id).startsWith('inbox:')) return workspace.citation(String(id).slice(6));
    const source = state.sources.find(x => x.id === id);
    return source ? askButton('book-original','#' + id + '　' + source.title + ' · v' + source.revision,
      'page','link',attr('id',id)) : '<small>缺少所引版本</small>';
  }

  const planFor = card => paper?.plans.find(p=>p.card_id === card.id);

  function pinnedVersion(id) {
    const pinned = state.sources.find(s=>s.id === id);
    const current = pinned && state.sources.find(s=>s.locator === pinned.locator);
    if (!current || current.id === id) return citationButton(id);
    return '<div class="version-change">' + citationButton(id) +
      askButton('book-original','该出处已更新至 v' + current.revision,'next','link',attr('id',current.id)) + '</div>';
  }

  function cardRow(card) {
    const review = card.review;
    const due = card.due <= dateUTC() ? '已到期' : '待回看';
    return '<article class="book-card" id="decision-' + card.id + '">' +
      '<div class="bar"><strong>判断 #' + card.id + ' · ' + decisions[card.decision] + '</strong>' +
      '<span class="signal ' + (review ? 'hit' : due === '已到期' ? 'gap' : '') + '">' +
      (review ? '已复盘' : due) + '</span></div><small>' + fmt(card.at) + ' 记录　·　' +
      e(card.due) + ' 回看（UTC）</small><h3>' + e(card.thesis) + '</h3>' +
      '<p>最强反证　' + e(card.disproof) + '</p><p>下次观察　' + e(card.next_step) + '</p>' +
      '<div class="actions card-refs">' + (card.source_ids.map(pinnedVersion).join('') + (card.inbox_ids||[]).map(workspace.citation).join('') ||
        '<small>未引用收件箱资料</small>') + '</div>' +
      (paper ? paperLedger.summary(card, planFor(card)) : '') +
      (review ? '<div class="review-result"><b>' + outcomes[review.result] + '</b>　<small>' + fmt(review.at) +
        '</small><p>' + e(review.note) + '</p></div>' :
        askButton('book-review','记录复盘','log','btn',attr('id',card.id))) + '</article>';
  }

  function render() {
    const sources = state.sources, cards = state.cards;
    root.innerHTML =
      '<section class="panel book-block"><div class="bar list-head"><h2>个人收件箱 · ' + sources.length +
      '</h2>' + askButton('book-source','粘贴资料','plus','btn primary') + '</div>' +
      '<div class="book-section">' +
      (sources.length ? sources.map(sourceRow).join('') :
        '<p>粘贴一段原文，分开记录阅读价值和对本事项的影响。仅保存在本人的当前批次中。</p>') +
      '</div></section><section class="panel book-block"><div class="bar list-head"><h2>证据问答</h2>' +
      '<small>本地原文检索</small></div><div class="book-section">' +
      '<p>仅查每个出处的最新版，保留原句和行号。没有直接证据时说明缺口。</p>' +
      '<div class="actions book-questions">' + Object.entries(questions).map(([k,title])=>
        askButton('book-ask',title,'','btn',attr('key',k) + ' aria-pressed="' + (question === k) + '"')).join('') +
      '</div><div id="book-answer" role="status">' + answer + '</div></div></section>' +
      '<section class="panel book-block"><div class="bar list-head"><h2>判断与复盘 · ' + cards.length +
      '</h2>' + askButton('book-card','写判断卡','edit','btn') + '</div>' +
      '<div class="book-section">' + (cards.length ? cards.map(cardRow).join('') :
        '<p>写下假设、最强反证和复盘日期。即使决定等待或放弃，也能在到期后核对当时的理由。</p>') +
      '</div></section>';
  }

  function reveal(selector) {
    const el = root.querySelector(selector);
    if (!el) return;
    if (el.matches('details')) el.open = true;
    el.scrollIntoView({block:'nearest'});
    el.setAttribute('tabindex','-1');
    el.focus({preventScroll:true});
  }

  async function save(payload, execution = false) {
    const target = execution ? ledgerPath() : path();
    const version = execution ? paper.version : state.version;
    const result = await req(target,{...payload,expected_version:version,request_id:formKey});
    dlg.close();
    const id = execution || payload.action === 'review' ? payload.card_id : result.version;
    const source = payload.action === 'source';
    await show(task);
    if (screen === 'today') await updateDue();
    if (!result.duplicate) reveal(source ? '#source-' + id : '#decision-' + id);
    notify(result.duplicate ? '已有相同记录，未重复写入' :
      execution ? '已记录模拟操作，未提交订单' : '已保存在本批次的个人记录中');
  }

  function paste(source = null, correcting = null) {
    const sample = task.instrument === 'NASDAQ:MU' && !source
      ? askButton('book-sample','填入 MU 模拟样例','page','link') : '';
    modal(correcting ? '录入同一出处的新版本' : '粘贴资料',
      '<p class="tip">只保存粘贴的内容。相同原文自动去重，同一出处的更正单独留版。</p>' + sample +
      field('标题','title',source?.title || '','text','required maxlength="160"') +
      field('出处与位置','locator',source?.locator || '','text',
        'required maxlength="500"' + (correcting ? ' readonly' : '')) +
      area('text','原文','保留换行，便于核对行号',source?.text || '',20000),
      '预览分诊',async draft=>{
        const original = $('#action-form');
        const advice = await req(path() + '/triage',draft);
        if (!dlg.open || original !== $('#action-form')) return;
        dlg.close();
        modal('确认分诊','<p class="tip">' + e(draft.title) + ' · ' + e(draft.locator) + '</p>' +
          '<blockquote class="book-quote">' + e(draft.text) + '</blockquote>' +
          '<p class="tip">根据本地关键词提出建议，你可以修改。保存只更新个人收件箱。</p>' +
          duo(menu('grade','阅读价值',priorities,advice.grade),menu('impact','决策影响',impacts,advice.impact)) +
          area('reason','分诊依据','',advice.reason) + askButton('book-edit','返回修改原文','','link'),
          '确认保存',data=>save({action:'source',...draft,...data,replaces_id:correcting}));
        dlg.querySelector('[data-do="book-edit"]').onclick = () => { if (!busy) { dlg.close(); paste(draft,correcting); } };
      });
  }

  function sample() {
    const form = $('#action-form');
    form.elements.title.value = '美光季度指引摘要';
    form.elements.locator.value = '模拟公告 · 第 2 页';
    form.elements.text.value = '本季度非 GAAP 毛利率指引为 56% 至 58%。\n主要风险是下游需求恢复慢于预期。';
  }

  async function ask(key, query) {
    const area = root.querySelector('#book-answer');
    answer = question = '';
    area.textContent = '正在核对原文…';
    let result;
    try {
      result = await req(path() + '/lookup', query === undefined ? {question:key} : {question:key,query});
    } catch (error) {
      area.textContent = '本次检索未完成，请重试。';
      throw error;
    }
    if (dlg.open) dlg.close();
    if (result.version !== state.version || result.portfolio_version !== board.portfolio.version) {
      await refresh();
      if (!state || result.version !== state.version || result.portfolio_version !== board.portfolio.version) {
        notify('资料又有更新，请按最新版重新查找。');
        return;
      }
    }
    question = key;
    answer = '<div class="book-response"><b>' + e(query || questions[key]) + ' · ' +
      (result.state === 'found' ? '找到原文' : '待补证') + '</b><p>' + e(result.reason) + '</p>' +
      result.citations.map(c=>'<blockquote>' + e(c.quote) + '</blockquote>' +
        '<small>' + e(c.locator) + ' · 第 ' + c.line + ' 行</small>' + citationButton(c.source_id)).join('') + '</div>';
    render();
    reveal('#book-answer');
  }

  function draftCard() {
    const incoming = board.day.contexts[task.task_id]?.materials || [];
    const shared = incoming.map(ref=>{
      const source = board.portfolio.inbox.find(i=>i.id === ref.id);
      return '<label class="source-ref"><input type="checkbox" name="inbox_ids" value="' +
        ref.id + '">收件箱　' + e(source.title) + ' · v' + source.revision + '</label>';
    }).join('');
    const refs = shared + state.sources.map((s,i)=>'<label class="source-ref"><input name="source_ids" type="checkbox" value="' +
      s.id + '"' + (i === 0 ? ' checked' : '') + '>' + sourceLabel(s) + '</label>').join('');
    modal('写判断卡','<p class="tip">' + e(task.instrument) + ' · ' + e(task.lot) +
      '　保留本人判断和引用的原始版本。</p>' +
      duo(menu('decision','本次决定',decisions,'wait'),field('回看日（UTC）','due',dateUTC(),'date','required min="' + dateUTC() + '"')) +
      area('thesis','这一笔在判断什么？','写下最重要的假设') +
      area('disproof','什么会推翻它？','具体的失效条件或最强反证') +
      area('next_step','下次观察什么？','需要的原件、事件或数字') +
      (refs ? '<fieldset class="card-sources"><legend>引用资料版本</legend>' + refs + '</fieldset>' : ''),
      '保存判断',data=>{
        const ids = new FormData($('#action-form')).getAll('source_ids').map(Number);
        const inboxIds = new FormData($('#action-form')).getAll('inbox_ids').map(Number);
        return save({...data,action:'card',source_ids:ids,inbox_ids:inboxIds});
      });
  }

  function review(card) {
    modal('记录复盘','<p class="tip">原判断　' + e(card.thesis) + '</p><p>反证　' + e(card.disproof) +
      '</p><p>原定观察　' + e(card.next_step) + '</p>' +
      menu('result','核对结果',outcomes,'unclear') +
      area('note','这次核对有什么发现？','对照原件和实际变化，记录判断偏差和下一步') +
      '<p class="tip">保存后保留原判断和本次复盘。后续改判请另建一张卡。</p>',
      '保存复盘',data=>save({action:'review',card_id:card.id,...data}));
  }

  async function act(what, id, key) {
    if (!state || task.task_id !== detail?.task_id) return;
    const card = state.cards.find(c => c.id === Number(id));
    if (what === 'book-source') return paste();
    if (what === 'book-sample') return sample();
    if (what === 'book-correct') return paste(state.sources.find(s=>s.id === Number(id)),Number(id));
    if (what === 'book-original') return reveal('#source-' + Number(id));
    if (what === 'book-ask') {
      if (key === 'search') return modal('按关键词查找',field('查找原文','query','','text','required maxlength="160"'),
        '查找', data=>ask(key,data.query));
      return ask(key);
    }
    if (what === 'book-card') return draftCard();
    if (what === 'book-review' && card) return review(card);
    if (what === 'book-paper' && card && paper) return paperLedger.open(card,planFor(card),data=>save(data,true));
  }

  return Object.freeze({reset, show, act, reveal});
})();
