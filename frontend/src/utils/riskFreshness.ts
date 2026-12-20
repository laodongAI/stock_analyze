/** All unzoned collection times are exchange-local. Evaluation time is never a quote. */
export function freshness(stamp:string|null|undefined, now:number, ttl:number) {
  const ms=stamp ? Date.parse(stamp.replace(" ","T")+(/Z$|[+-]\d\d:\d\d$/i.test(stamp)?"":"+08:00")) : NaN;
  const age=Math.floor((now-ms)/1000);
  if(!Number.isFinite(age) || age<0)return {age:null,stale:true,text:age<0?"时间异常":"时间缺失"};
  const days=Math.floor(age/86400), hours=Math.floor(age%86400/3600);
  const text=days ? days+"天"+(hours?hours+"小时":"") : hours ? hours+"小时" :
    age>=60 ? Math.floor(age/60)+"分钟" : age+"秒";
  return {age,stale:now-ms>ttl*1000,text};
}

export function freshnessSummary(items:[string,string|null|undefined,number][],now:number) {
  const rows=items.map(([name,stamp,ttl])=>({name,stamp,...freshness(stamp,now,ttl)}));
  const oldest=rows.filter(r=>r.age!==null).sort((a,b)=>b.age!-a.age!)[0];
  const missing=rows.filter(r=>r.age===null).length;
  return {rows,stale:rows.some(r=>r.stale),text:(oldest?"最大滞后 "+oldest.text+" · "+oldest.name:"无有效时间")+
    (missing?" · "+missing+" 项时间待核":"")};
}
