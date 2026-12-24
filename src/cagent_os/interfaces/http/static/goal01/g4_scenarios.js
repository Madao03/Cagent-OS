'use strict';

// Use current G1 data only when drafting. Saved decisions render exclusively
// from their own inputs and marks, even when the current book has changed.
window.g4Scenarios=(()=>{
  const fold=(label,html)=>'<details class="g-fold"><summary>'+e(label)+'</summary>'+html+'</details>';
  const note=text=>'<p class="g-dim">'+e(text)+'</p>';
  const num=(v,digits=6)=>v==null||v===''?'—':Number(v).toLocaleString('en-US',{maximumFractionDigits:digits});
  const pct=v=>v==null?'—':num(v,2)+'%';
  const stamp=v=>v&&Number.isFinite(Date.parse(v))?new Date(v).toISOString().slice(0,16).replace('T',' ')+' UTC':'时点待核';
  const source=q=>note((q.source||'行情待核')+' · 收盘 '+stamp(q.as_of)+' · 系统可用 '+stamp(q.available_at)+(q.revision?' · v'+q.revision:''));
  const table=(headers,rows)=>'<div class="g-scroll"><table><thead><tr>'+headers.map(h=>'<th scope="col">'+e(h)+'</th>').join('')+
    '</tr></thead><tbody>'+rows.map(cells=>'<tr>'+cells.map(v=>'<td>'+e(v)+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>';

  function fields({instrument,lot_id,scenario,synthetic}){
    if(synthetic)return note('合成信号只作独立演练，不带入行情和组合。');
    const s=scenario||{}, {quotes,book}=board.g1, q=quotes[instrument];
    const lot=book.positions.find(p=>p.lot_id===Number(lot_id)&&p.instrument===instrument);
    const cash=book.positions.filter(p=>p.instrument==='CASH:'+q?.currency);
    const amount=(label,key)=>field(label,'sc_'+key,s[key]??'','number','step="any" min="'+(key==='cash_pct'?-100:0)+'"');
    const day=(label,key)=>field(label,'sc_'+key,s[key]||'','date','');
    const data=[instrument,q?.status==='ok'?'日收盘 '+num(q.price)+' '+q.currency:'待核收盘价',
      lot?lot.lot+' × '+lot.quantity:'独立观察',cash.length?'同币种现金 '+num(cash.reduce((n,p)=>n+Number(p.quantity),0)):'同币种现金待核'];
    const options=Object.keys(quotes).filter(k=>k!==instrument&&quotes[k].currency===q?.currency);
    if(s.replacement&&!options.includes(s.replacement))options.push(s.replacement);
    const picker='<label>换入工具<select name="sc_replacement"><option value="">暂不替换</option>'+
      options.map(k=>'<option value="'+e(k)+'"'+(k===s.replacement?' selected':'')+'>'+e(k+' · '+(quotes[k]?.status==='ok'?num(quotes[k].price):'收盘待核'))+'</option>').join('')+'</select></label>';
    return fold('估值、风险与备选试算 · 可选',note(data.join(' · '))+
      note('共用上面的计划期限。金额按报价币种填写，费用按每单位计。确认免费时填 0，未知留空。')+
      fold('有没有保守估值？',amount('每单位保守估值','valuation')+note('趋势交易没有估值依据时留空。'))+
      fold('哪些价格会改变判断？',
        duo(amount('基准目标价','target'),amount('失效时预计价格','stop'))+
        duo(amount('保守情景价','bear'),amount('乐观情景价','bull'))+
        fold('限定新增区间',duo(amount('下限','entry_low'),amount('上限','entry_high')))+
        fold('期限不同才单列',duo(day('目标截至','target_horizon'),day('失效截至','stop_horizon'))))+
      fold('买入、退出和跳空成本是多少？',
        duo(amount('新增买入费用','buy_cost'),amount('退出费用 · 含原仓','exit_cost'))+
        duo(amount('失效时额外滑点','slippage'),amount('再跳空的额外损失','gap')))+
      fold('最多承受多少损失？',
        amount('分给该工具全部批次的账户损失预算','risk_budget')+
        duo(amount('扣除现仓后主题剩余额度','theme_room'),amount('最小交易单位','unit'))+
        note('按已记录的同币种现金均可用估算。主题额度请扣除相关持仓的压力损失。'))+
      fold('不动、留现金，还是替换？',lot?
        note('同上方基准目标价与退出费用比较，现金收益用整个持有期的净收益率。')+
        amount('同期现金净收益率（%）','cash_pct')+picker+
        duo(amount('换入工具目标价','replacement_target'),amount('换入工具往返总费用','replacement_cost'))+
        fold('换入期限不同才单列',day('换入目标截至','replacement_horizon')):
        note('观察时没有需要卖出的批次。可记录等待期内约定的现金结果。')+amount('同期现金净收益率（%）','cash_pct')));
  }

  function read(form){
    const result={};
    for(const [name,value] of Object.entries(form)){
      if(!name.startsWith('sc_'))continue;
      delete form[name];
      if(String(value).trim())result[name.slice(3)]=String(value).trim();
    }
    return result;
  }

  function rewards(r,s){
    const rows=(r.cases||[]).map(v=>[v.label,num(v.target),num(v.gain),v.ratio==null?'无正收益':num(v.ratio,2)+' 倍']);
    return fold('计划盈亏比 · 从收盘价新增',
      (r.gap?note(r.gap):'')+
      (r.loss!=null?note('失效价 '+num(s.stop)+' · 往返费用 '+num(r.fee)+' · 滑点 '+num(s.slippage)+' · 单位损失 '+num(r.loss)+' · 跳空后 '+num(r.stress)):'')+
      (rows.length?table(['情景','目标价','单位净收益','盈亏比'],rows):'')+
      note('净收益 = 目标价 − 收盘价 − 往返费用。除以失效损失（收盘价 − 失效价 + 往返费用 + 滑点）得到计划盈亏比。跳空压力另计。'));
  }

  function exposure(r,b,s){
    const status=r.over_budget_by?'模拟压力损失超预算 '+num(r.over_budget_by):'原仓与新增分开看';
    return fold('仓位管理 · '+status,
      (b.gap?'':note(b.quantity?'本批 '+b.quantity+' × 成本价 '+num(b.cost_price)+' · 原仓浮动盈亏 '+num(b.unrealized_pnl):'本次未关联持仓批次')+
        note('同工具共 '+num(b.held)+' · 占同币种组合 '+pct(b.weight_pct)+' · 现金 '+num(b.cash)))+
      (r.held_loss!=null?note('从收盘价继续持有，含退出费用、滑点与额外跳空 '+num(s.gap)+'。本批压力损失 '+num(r.lot_loss)+' · 全部批次 '+num(r.held_loss)):'')+
      (r.gap?note(r.gap):note('模拟新增上限 '+num(r.add_limit,12)+' · 合计压力损失 '+num(r.combined_loss)+
        ' · 损失预算 '+num(s.risk_budget)+' · 主题剩余额度 '+num(s.theme_room)+' · 交易单位 '+num(s.unit))+
        note('预算先扣同工具全部原仓压力损失。再按剩余预算、主题额度和同币种现金分别算上限，取最小值并向下取整到交易单位。'))+
      note('同币种现金按全部可用估算。与其他持仓的相关风险需在主题剩余额度里手动扣除。'));
  }

  function compare(c,b,s,mark){
    const rows=c.rows||[], alt=c.alternative;
    const options=[
      ['持有不动','保留 '+(b.lot||'原有组合')],
      ['保留现金',b.lot?'该批退出后留现金':'保留现有现金'],
      ['替换',b.lot?(alt?'用该批换入 '+alt.instrument:'换入工具待选'):'未指定换出批次']
    ];
    const result=rows.length?table(['方案','净收益率','差值','持平价'],
      rows.map(row=>[row.label,pct(row.return_pct),num(row.vs_hold_pp,2),num(row.break_even)])):table(['方案','假设'],options);
    return fold('机会成本 · 持有不动、保留现金与替换',
      (c.gap?note(c.gap):note('以 '+mark.instrument+' · '+b.lot+' 为原仓。退出费用 '+num(s.exit_cost)+' · 基准价 '+num(s.target)+' · 同期现金收益 '+pct(s.cash_pct)))+
      (alt?note('拟换入 '+alt.instrument+' · 收盘 '+num(alt.price)+' '+(alt.currency||'')+' · 目标 '+num(s.replacement_target)+' · 往返费用 '+num(s.replacement_cost))+source(alt):'')+
      result+rows.filter(v=>v.gap).map(v=>note(v.label+' · '+v.gap)).join('')+
      (rows.some(v=>v.return_pct!=null)?note('差值是同期净收益率比不动多出的百分点。原仓期末价超过持平价时，不动收益更高。')+
        note('不动按期末退出估算。留现金或替换先扣原仓退出费用，再按全部净额计息或按收盘价等比例换入，换入目标价扣往返费用。未做交易单位取整。'):''));
  }

  function render(value,context={}){
    if(!value)return '';
    const {mark,inventory:b,assumptions:s}=value;
    const range=(s.entry_low||s.entry_high)?note('新增区间 '+num(s.entry_low)+' 至 '+num(s.entry_high)):'';
    return fold('六维检查 · 模拟试算与备选比较',
      note('试算于 '+stamp(value.at)+' · '+mark.instrument+' · 日收盘 '+num(mark.price)+' '+(mark.currency||''))+source(mark)+
      (value.gap?note(value.gap):'')+
      '<div class="g-axes"><div><b>确定性</b><p>'+e(context.thesis||'假设待核')+'</p>'+
      (context.evidence?note(context.evidence):'')+note('反证 · '+(context.disproof||'待补'))+'</div>'+
      '<div><b>择时与持有期</b><p>'+e(context.waiting_for||'等待条件待定')+'</p>'+note('截至 '+(value.horizon||'待定'))+range+
      (s.target_horizon?note('目标截至 '+s.target_horizon):'')+(s.stop_horizon?note('失效截至 '+s.stop_horizon):'')+
      (s.replacement_horizon?note('替换截至 '+s.replacement_horizon):'')+'</div></div>'+
      fold('安全边际 · '+(value.margin_pct==null?'待定':pct(value.margin_pct)),
        note(s.valuation?'（保守估值 '+num(s.valuation)+' − 收盘价 '+num(mark.price)+'）÷ 保守估值':'暂无可靠估值锚，可单独看交易情景。'))+
      rewards(value.returns,s)+exposure(value.risk,b,s)+compare(value.comparison,b,s,mark));
  }

  return {fields,read,render};
})();
