'use strict';

// The open decision supplies the scope. Even an imported file contains events only.
window.executionForms=(()=>{
  const kinds={
    self_report:'自报待核',intent:'操作意图',timeout:'核对超时',order:'模拟委托',
    fill:'模拟成交',cancel:'撤销',reject:'拒绝',expire:'委托到期',balance:'余量对账',outcome:'期末结果'
  };
  const statements=['self_report','intent','timeout'];
  const limit=262144;
  const hint=text=>'<p class="p-hint">'+e(text)+'</p>';
  const select=(name,title,options,current)=>'<label>'+e(title)+'<select name="'+name+'" required>'+
    Object.entries(options).map(([value,label])=>'<option value="'+e(value)+'"'+
      (current===value?' selected':'')+'>'+e(label)+'</option>').join('')+'</select></label>';
  const identifier=(name,title,value='',attributes='required')=>field(title,name,value,'text',
    'maxlength="96" autocomplete="off" spellcheck="false" autocapitalize="off" '+attributes);
  const number=(name,title,required=false)=>field(title,name,'','text',
    'inputmode="decimal" maxlength="29" pattern="(0|[1-9][0-9]{0,15})(\\.[0-9]{1,12})?" '+
    'title="非负十进制数，整数最多 16 位，小数最多 12 位" '+(required?'required':''));
  const local=ms=>dateLocal(ms)+':'+new Date(ms).toISOString().slice(17,19);
  const deadline=view=>view.horizon?view.horizon+'T00:00:00Z':'';
  const due=view=>Date.parse(deadline(view))<=Date.now();

  function description(view){
    return '<p class="tip"><strong>'+e(view.instrument)+' · '+e(view.lot||'空仓观察')+'</strong>　计划 #'+
      e(view.plan)+' · v'+e(view.revision)+'<br>模拟账户 '+e(view.account)+' · 场所 '+e(view.venue)+'</p>';
  }

  function eventFields(view,kind){
    if(statements.includes(kind))return hint('仅记录原话，不推算成交数量或改变持仓。');
    if(kind==='order')return duo(select('side','委托方向',{'':'选择方向',buy:'买入',sell:'卖出'},''),
      number('qty','委托数量',true))+number('price','委托参考价 · 市价单留空')+
      field('失效时间 · 本机时间，可留空','expires_at','','datetime-local','step="1"');
    if(kind==='balance')return number('qty','此批次已核余量 · 可填 0',true)+
      hint('填写这一批的总余量，只用于核对成交流水。');
    if(kind==='outcome')return duo(number('price','标的期末价'),number('low','等待期最低价'))+
      duo(number('benchmark_price','基准期末价'),number('benchmark_cost','基准每单位往返成本'))+
      hint('三项价格至少填写一项。费用未知留空，确认免费才填 0。');
    const orders=view.execution?.orders||[];
    const order=identifier('order_id','原委托号','','required list="g4b-orders"')+
      '<datalist id="g4b-orders">'+orders.map(o=>'<option value="'+e(o.order_id)+'">'+
        (o.side==='buy'?'买':'卖')+' '+e(o.qty)+' · 剩余 '+e(o.remaining)+'</option>').join('')+'</datalist>';
    if(kind==='fill')return order+duo(number('qty','本次成交数量',true),number('price','成交价',true))+
      number('fee','本次总手续费 · 未知留空，确认免费才填 0');
    return order+number('qty',kind==='cancel'?'撤销数量 · 留空撤销全部剩余量':'未成数量 · 可留空');
  }

  function eventBody(view,kind){
    if(kind==='outcome'&&!due(view))return hint(view.horizon?
      '本版还未到期。请在 '+view.horizon+' 00:00 UTC 后录入期末结果。':
      '本版事前未约定截止日，无法录入期末结果。');
    const statement=statements.includes(kind);
    const label=statement?'记录编号 · 可修改':kind==='order'?'委托号':kind==='fill'?'成交回报号':'回报编号';
    const current=Math.max(Date.now(),Math.ceil(Date.parse(view.confirmed_at)/1000)*1000);
    const time=kind==='outcome'?
      hint('按事前约定的 '+view.horizon+' 00:00 UTC 记入期末。'):
      field('发生时间 · 本机时间','at',local(current),'datetime-local','required step="1"')+
      hint('本版于 '+local(view.confirmed_at).replace('T',' ')+' 确认。晚到回报仍填原发生时间。');
    return identifier('event_id',label,statement?uid():'')+time+eventFields(view,kind)+
      '<label>'+(statement?'本人原话或核对情况':'备注 · 可选')+
      '<textarea name="note" rows="2" maxlength="2000" '+(statement?'required':'')+'></textarea></label>'+
      (kind==='order'?'':'<details class="p-fold"><summary>更正已有记录</summary>'+
        identifier('replaces','要更正的原编号','','placeholder="新增记录请留空"')+
        hint('使用新的回报编号，重新填写同类型的完整记录。原记录会保留。')+'</details>');
  }

  function manualEvent(view,fields,original){
    const event=Object.fromEntries(Object.entries(fields).filter(([,v])=>v.trim()));
    for(const name of ['event_id','order_id','replaces']){
      if(event[name]&&!/^[A-Za-z0-9][-A-Za-z0-9_.:]{0,95}$/.test(event[name]))
        throw Error('编号须以英文字母或数字开头，可含短横线、下划线、点和冒号。');
    }
    const zero=value=>/^0(?:\.0+)?$/.test(value);
    if((event.kind!=='balance'&&zero(event.qty))||[event.price,event.low,event.benchmark_price].some(zero))
      throw Error('价格和数量须大于 0，已核余量可以为 0。');
    if(original){
      // Preserve the exact UTC instant, including any sub-second precision
      // a datetime-local field would otherwise discard.
      event.kind=original.kind;
      event.at=original.at;
      event.replaces=original.event_id;
      if(original.order_id)event.order_id=original.order_id;
    }else if(event.kind==='outcome'){
      if(!due(view))throw Error('请在约定期限到达后填写期末结果。');
      if(!event.price&&!event.low&&!event.benchmark_price)throw Error('请至少填写一项价格。');
      event.at=deadline(view);
    }else{
      for(const key of ['at','expires_at']){
        if(!event[key])continue;
        const ms=Date.parse(event[key]);
        if(!Number.isFinite(ms)||!local(ms).startsWith(event[key]))throw Error('请核对本机日期和时间。');
        event[key]=new Date(ms).toISOString();
      }
      if(Date.parse(event.at)<Date.parse(view.confirmed_at)||Date.parse(event.at)>Date.now())
        throw Error('发生时间须在本版确认后，且不能晚于现在。');
      if(event.expires_at&&Date.parse(event.expires_at)<=Date.parse(event.at))
        throw Error('委托失效时间必须晚于委托发生时间。');
    }
    return JSON.stringify(event);
  }

  function manual(view,mode,submit,original){
    const kind=Object.hasOwn(kinds,mode)?mode:'self_report';
    modal(original?'更正模拟回报':'录入模拟回报',description(view)+
      (original?hint('更正 '+original.event_id+' · '+kinds[kind]+'。保留原发生时间及历史内容，请填写新编号。'):select('kind','记录类型',kinds,kind))+
      '<div id="g4b-event"></div>','保存模拟记录',
      fields=>submit('manual',manualEvent(view,fields,original)));
    if(original){
      $('#g4b-event').innerHTML=eventBody(view,kind);
      const controls=$('#action-form').elements;
      for(const name of ['qty','price','fee','low','benchmark_price','benchmark_cost','note','order_id']){
        if(controls[name])controls[name].value=original[name]??'';
      }
      if(controls.at){controls.at.value=local(original.at);controls.at.readOnly=true;}
      if(controls.order_id)controls.order_id.readOnly=true;
      controls.replaces.closest('details').remove();
      return;
    }
    const picker=dlg.querySelector('[name=kind]');
    function render(){
      dlg.querySelector('.warning').textContent='';
      $('#g4b-event').innerHTML=eventBody(view,picker.value);
      dlg.querySelector('[type=submit]').disabled=picker.value==='outcome'&&!due(view);
    }
    picker.onchange=render;
    render();
  }

  function sample(view,format){
    // Generate one repeatable template per revision, never submit on selection.
    const at=new Date(Math.ceil(Date.parse(view.confirmed_at)/1000)*1000+1000).toISOString();
    const prefix='example-'+view.plan+'-'+view.revision+'-';
    const rows=[
      {kind:'self_report',event_id:prefix+'claim',at,note:'演练中已手动减仓，等待核对。'},
      {kind:'timeout',event_id:prefix+'check',at,note:'模拟核对超时。'}
    ];
    if(format==='json')return JSON.stringify(rows,null,2);
    return ['kind,event_id,at,note',...rows.map(row=>[row.kind,row.event_id,row.at,row.note].join(','))].join('\n');
  }

  function fileForm(view,submit){
    modal('导入模拟回报',description(view)+
      hint('仅导入脱敏模拟记录，不含账户、批次、入库时间或凭证。整批通过才保存。')+
      select('format','文件格式',{csv:'CSV 表格',json:'JSON 数组'},'csv')+
      '<label>选择本机文件 · UTF-8，最多 256 KB<input id="g4b-file" type="file" accept=".csv,.json"></label>'+
      '<label>文件内容 · 也可直接粘贴，最多 256 条<textarea name="content" rows="6" required spellcheck="false" maxlength="'+limit+'"></textarea></label>'+
      '<button type="button" class="p-link" id="g4b-sample">填入所选格式的待核示例</button>'+
      hint('每条含 kind、event_id 和带时区的 at。JSON 中数量和价格须加双引号。'),
      '校验并导入',fields=>{
        if(!fields.content?.trim()||fields.content.length>limit)throw Error('请检查文件内容和长度。');
        return submit(fields.format,fields.content);
      });
    const form=$('#action-form'),area=form.elements.content,format=form.elements.format;
    const file=$('#g4b-file'),fill=$('#g4b-sample'),warning=form.querySelector('.warning');
    fill.onclick=()=>{
      warning.textContent='';
      file.value='';
      area.value=sample(view,format.value);
    };
    file.onchange=async()=>{
      const selected=file.files[0];
      if(!selected)return;
      const controls=[file,area,format,fill,form.querySelector('[type=submit]')];
      controls.forEach(control=>control.disabled=true);
      warning.textContent='';
      area.value='';
      try{
        if(!/\.(csv|json)$/i.test(selected.name)||!selected.size||selected.size>limit)
          throw Error('请选择非空的 CSV 或 JSON 文件，最多 256 KB。');
        const data=await selected.arrayBuffer();
        area.value=new TextDecoder('utf-8',{fatal:true}).decode(data);
        format.value=selected.name.toLowerCase().endsWith('.json')?'json':'csv';
      }catch(error){
        file.value='';
        warning.textContent=error instanceof TypeError?'请用 UTF-8 编码保存文件后再试。':error.message;
      }finally{
        controls.forEach(control=>control.disabled=false);
      }
    };
  }

  function open(view,mode,done,original){
    const {plan,revision,account,venue,version}=view;
    const submit=async(format,content)=>{
      const button=dlg.querySelector('[type=submit]');
      if(button.disabled)return;
      button.disabled=true;
      try{
        const result=await req('/g4b/reports',{plan,revision,account,venue,expected_version:version,
          request_id:formKey,format,content});
        dlg.close();
        await done(result);
      }finally{
        button.disabled=false;
      }
    };
    if(mode==='file')fileForm(view,submit);
    else manual(view,mode,submit,original);
  }
  return {open};
})();
