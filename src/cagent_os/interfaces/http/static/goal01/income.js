'use strict';

// The same signed statement drives the desktop flows and the narrow-screen ledger.
// Only the supplied edition is used. No balancing plug, gain/loss sign reversal or
// conversion of an earnings release into a cash-flow statement.
window.g3Income = (() => {
  const fmt = x => x.toLocaleString('en-US');
  const sign = x => (x>0?'+':x<0?'−':'')+fmt(Math.abs(x));
  const valid = d => Array.isArray(d.segments) && d.segments.length &&
    d.segments.every(([label,n])=>typeof label==='string' && Number.isFinite(n)) &&
    [d.sales,d.cost,d.gross,d.opex,d.op,d.other,d.pre,d.tax,d.equity,d.net].every(Number.isFinite) &&
    d.segments.reduce((sum,[,n])=>sum+n,0)===d.sales &&
    d.sales-d.cost===d.gross && d.gross-d.opex===d.op &&
    d.op+d.other===d.pre && d.pre-d.tax+d.equity===d.net;

  function render(d){
    if(!valid(d))return '<p class="r-warning">金额或勾稽关系不完整，请核对原表。</p>';
    const {sales,cost,gross,opex,op,other,pre,tax,equity,net}=d;
    const ratio=n=>sales>0?(n>0&&n/sales<0.001?'&lt;0.1%':(100*n/sales).toFixed(1)+'%'):'—';
    const ledger=[
      ...d.segments.map(([label,n])=>['分部 · '+label,n,true]),['营业收入',sales,true],
      ['营业成本',-cost],['毛利',gross,true],['营业费用净额',-opex],['营业利润',op,true],
      ['利息及其他净额',other],['税前利润',pre,true],[tax<0?'所得税收益':'所得税费用',-tax],
      ...(equity?[['权益法损益',equity]]:[]),['净利润',net,true]
    ];
    const table='<table class="r-ledger"><thead><tr><th>科目</th><th>百万美元</th><th>占收入</th></tr></thead><tbody>'+
      ledger.map(([label,n,total])=>'<tr><td>'+e(label)+'</td><td>'+ (total?fmt(n):sign(n))+'</td><td>'+ratio(n)+'</td></tr>').join('')+
      '</tbody></table>';
    if(sales<=0||d.segments.length>5||[cost,gross,opex,op,pre,tax,equity,net,pre-tax,...d.segments.map(s=>s[1])].some(n=>n<0)){
      return '<p class="r-warning">本期含反向科目、亏损或不适合绘图的拆分，按财报符号展示。</p>'+table;
    }

    const blue='var(--r-flow)',jade='var(--verified)',amber='var(--flag)';
    const scale=v=>160*v/Math.max(sales,pre,net);
    const pieces=[],bars=[],labels=[];
    const text=(x,y,t,cls='caption',color='var(--ink)',anchor='middle')=>
      labels.push('<text x="'+x+'" y="'+y+'" class="r-'+cls+'" text-anchor="'+anchor+'" fill="'+color+'">'+t+'</text>');
    const node=(x,y,n,c)=>{
      if(n>0)bars.push('<rect x="'+x+'" y="'+y+'" width="10" height="'+scale(n)+'" fill="'+c+'"/>');
    };
    function flow(x,y,x2,y2,n,c,alpha=.27){
      if(n<=0)return;
      const h=scale(n),a=x+10,b=a+(x2-a)*.46,f=x2-(x2-a)*.46;
      const start='M'+a+' '+y+' C'+b+' '+y+' '+f+' '+y2+' '+x2+' '+y2;
      pieces.push(h<1?'<path d="'+start+'" stroke="'+c+'" stroke-dasharray="3 4" fill="none"/>':
        '<path d="'+start+' v'+h+' C'+f+' '+(y2+h)+' '+b+' '+(y+h)+' '+a+' '+(y+h)+'Z" fill="'+c+'" fill-opacity="'+alpha+'"/>');
    }
    const main=(x,y,n,label,c)=>{
      node(x,y,n,c);text(x+5,22,label,'title');text(x+5,49,fmt(n),'amount');text(x+5,73,ratio(n),'percent',c);
    };
    const deduction=(x,y,to,n,label)=>{
      flow(x,y,to,325-scale(n),n,amber,.24);node(to,325-scale(n),n,amber);
      text(to+5,350,label);text(to+5,375,sign(-n),'sub',amber);
    };
    const add=(x,to,y,n,label,tx)=>{
      flow(x,277,to,y,n,blue,.42);node(x,277,n,blue);
      text(tx,315,label);text(tx,337,sign(n),'sub',blue);
    };
    text(10,30,'分部收入','title','var(--ink)','start');
    let from=78,to=102;
    d.segments.forEach(([label,n])=>{
      const h=scale(n);
      node(163,from,n,blue);flow(163,from,336,to,n,blue,.32);
      text(150,from+h/2-3,e(label),'caption','var(--ink)','end');
      text(150,from+h/2+19,fmt(n),'sub','var(--ink)','end');
      from+=h+32;to+=h;
    });
    main(336,102,sales,'营业收入',blue);
    main(520,96,gross,'毛利',jade);
    main(706,92,op,'营业利润',jade);
    main(894,88,pre,'税前利润',jade);
    main(1082,84,net,'净利润',jade);
    flow(336,102,520,96,gross,jade);deduction(336,102+scale(gross),520,cost,'营业成本');
    flow(520,96,706,92,op,jade,.34);deduction(520,96+scale(op),706,opex,'营业费用净额');
    flow(706,92,894,88,Math.min(op,pre),jade,.39);
    if(other>0)add(706,894,88+scale(op),other,'其他净收益',797);
    if(other<0)deduction(706,92+scale(pre),894,-other,'其他净损失');
    flow(894,88,1082,84,pre-tax,jade,.44);
    deduction(894,88+scale(pre-tax),equity?983:1082,tax,'所得税');
    if(equity)add(1030,1082,84+scale(pre-tax),equity,'权益法收益',1080);
    const description=d.symbol+' '+d.quarter+' · 营业收入 '+fmt(sales)+'，净利润 '+fmt(net)+' 百万美元';
    return '<div class="r-flow"><svg viewBox="0 0 1160 398" class="r-wide" role="img" aria-label="'+e(description)+'">'+
      pieces.join('')+bars.join('')+labels.join('')+'</svg><div class="r-small">'+table+'</div></div>';
  }
  return Object.freeze({render});
})();
