<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import ExpressionBuilder from "@/modules/strategy-v2/components/ExpressionBuilder.vue";
import { fetchStrategyNodes, fetchStrategyAssets, fetchStrategyVersions, fetchStrategySuites, fetchStrategyFeatures, fetchStrategyElements, createStrategyElement, createStrategyElementVersion, fetchStrategyElementVersions, setStrategyElementLifecycle, runV1MigrationBatch, scanStrategyDataFiles, importStrategyDataFile, validateStrategyExpression, createStrategyAsset, createStrategyVersion, createStrategySuite, createStrategySuiteVersion, setStrategyAssetLifecycle, setStrategySuiteLifecycle, setStrategyNodeLifecycle } from "@/modules/strategy-v2/api";
import type { StrategyNodeSummary, StrategyExpression, StrategyKind } from "@/modules/strategy-v2/types";
import type { StrategyAssetSummary, StrategyVersionRecord, StrategySuiteRecord, StrategyElementSummary, StrategyElementVersionRecord, StrategyFeatureSummary } from "@/modules/strategy-v2/api";

type Layer = "elements" | "strategies" | "suites";
const layer = ref<Layer>("elements");
const query = ref("");
const kind = ref<StrategyKind>("selection");
const loading = ref(false);
const nodes = ref<StrategyNodeSummary[]>([]);
const elements = ref<StrategyElementSummary[]>([]);
const elementEditorVisible = ref(false);
const elementSaving = ref(false);
const elementName = ref("");
const elementDescription = ref("");
const elementExpression = ref<StrategyExpression | null>(null);
const selectedElement = ref<StrategyElementSummary | null>(null);
const elementVersions = ref<StrategyElementVersionRecord[]>([]);
const elementEditingVersion = ref<number | null>(null);
// 特征目录列表：使用 api 层的精确类型（valueType 为值类型联合），
// 以便直接传给 ExpressionBuilder 的 features 属性而不产生类型冲突。
const features = ref<StrategyFeatureSummary[]>([]);
const assets = ref<StrategyAssetSummary[]>([]);
const suites = ref<StrategySuiteRecord[]>([]);
const selectedNode = ref<StrategyNodeSummary | null>(null);
const nodeDialogVisible = ref(false);
const selectedAsset = ref<StrategyAssetSummary | null>(null);
const assetVersions = ref<StrategyVersionRecord[]>([]);
const editorVisible = ref(false);
const suiteEditorVisible = ref(false);
const editorMode = ref<"create" | "version">("create");
const assetName = ref("");
const assetDescription = ref("");
const expression = ref<StrategyExpression | null>(null);
const editingVersion = ref<number | null>(null);
const saving = ref(false);
const strategySourceId = ref("");
const selectionConfig = reactive({
 target_count:10,min_amount:20000000,min_hist_days:3,min_price:90,max_price:150,max_premium:30,
 require_stock_linkage:true,market_states:["bull","range"] as string[],
 enabled_rules:["opening_15m_strength","prior_2day_price_volume","macd_acceleration","kdj_bottom_turn","higher_high_higher_low","stock_bond_relative_strength","second_bottom_confirmation"] as string[],
 weights:{amount:0.2,relative_strength:0.2,support:0.15,momentum:0.15,volume:0.1,prior_2day:0.1,structure:0.1},
});
const buyConfig = reactive({entry_style:"kdj_node",entry_phases:["PRE","AT","POST"] as string[],j_bottom:25,vol_ratio_min:1.25,require_above_ma20:true,require_stock_strong:true});
const sellConfig = reactive({j_top:80,max_hold_bars:24,green_mode:"state",exit_on_index_green:"all",require_break_prev_low:true});
const riskPolicy = reactive({max_trade_loss_pct:2,stop_loss_pct:1.5,max_single_position_pct:15,max_total_position_pct:60,max_portfolio_drawdown_pct:8,max_participation_pct:5,order_valid_minutes:3,lot_size:10});
const suiteName = ref("");
const suiteId = ref("");
const migrationBusy = ref(false);
const migrationSummary = ref<import("@/modules/strategy-v2/api").V1MigrationBatchSummary | null>(null);
const fileScanVisible = ref(false);
const fileScanLoading = ref(false);
const fileImporting = ref("");
const fileScan = ref<import("@/modules/strategy-v2/api").StrategyDataFileScan | null>(null);
const suiteBindings = ref<Record<StrategyKind, {asset_id:string;version:number;content_hash:string}>>({
 selection:{asset_id:"",version:0,content_hash:""},buy:{asset_id:"",version:0,content_hash:""},
 sell:{asset_id:"",version:0,content_hash:""},risk:{asset_id:"",version:0,content_hash:""},
});
const options = ref<Record<StrategyKind, StrategyAssetSummary[]>>({selection:[],buy:[],sell:[],risk:[]});
const versionsByKind = ref<Record<StrategyKind, StrategyVersionRecord[]>>({selection:[],buy:[],sell:[],risk:[]});
const layerItems: Array<{key:Layer;label:string;desc:string}> = [{key:"elements",label:"01 基础元素",desc:"节点与特征契约"},{key:"strategies",label:"02 策略",desc:"四类策略资产"},{key:"suites",label:"03 策略套餐",desc:"绑定四类策略版本"}];
const kinds: Array<{value:StrategyKind;label:string}> = [
 {value:"selection",label:"选债策略"},{value:"buy",label:"买入策略"},
 {value:"sell",label:"卖出策略"},{value:"risk",label:"风控策略"},
];
const selectionRuleDefinitions=[
 {key:"opening_15m_strength",label:"开盘15分钟强弱"},{key:"prior_2day_price_volume",label:"前两日K线与成交量"},
 {key:"macd_acceleration",label:"15分钟MACD加速"},{key:"kdj_bottom_turn",label:"KDJ底部拐头"},
 {key:"higher_high_higher_low",label:"高低点逐步抬高"},{key:"stock_bond_relative_strength",label:"正股转债联动"},
 {key:"second_bottom_confirmation",label:"二次探底确认"},{key:"market_regime",label:"市场环境过滤"},
];
const visibleAssets = computed(()=>assets.value.filter(x=>!query.value || [x.name,x.asset_id,x.description].some(v=>String(v||"").toLowerCase().includes(query.value.toLowerCase()))));
const visibleElements = computed(()=>elements.value.filter(x=>!query.value || [x.name,x.element_id,x.description].some(v=>String(v||"").toLowerCase().includes(query.value.toLowerCase()))));
const visibleNodes = computed(()=>nodes.value.filter(x=>!query.value || [x.title,x.nodeId,x.description,...(x.tags||[])].some(v=>String(v||"").toLowerCase().includes(query.value.toLowerCase()))));
const visibleSuites = computed(()=>suites.value.filter(x=>!query.value || [x.name,x.suite_id,x.status].some(v=>String(v||"").toLowerCase().includes(query.value.toLowerCase()))));
async function load():Promise<void>{
 loading.value=true;
 try{
  if(layer.value==="elements") { const [nodeRows,elementRows,featureRows]=await Promise.all([fetchStrategyNodes({status:undefined,q:query.value||undefined}),fetchStrategyElements(query.value||undefined),fetchStrategyFeatures()]); nodes.value=nodeRows; elements.value=elementRows; features.value=featureRows; }
  else if(layer.value==="strategies") { const [assetRows,nodeRows,featureRows,elementRows]=await Promise.all([fetchStrategyAssets(kind.value),fetchStrategyNodes(),fetchStrategyFeatures(),fetchStrategyElements()]); assets.value=assetRows; nodes.value=nodeRows; features.value=featureRows; elements.value=elementRows; }
  else suites.value=await fetchStrategySuites();
 }catch(e){ElMessage.error(e instanceof Error?e.message:"策略资产加载失败");}
 finally{loading.value=false;}
}
watch([layer,kind],()=>{query.value="";void load();});
onMounted(()=>void load());
function openCreateElement():void{
 selectedElement.value=null;elementVersions.value=[];elementName.value="";elementDescription.value="";elementExpression.value=null;elementEditingVersion.value=null;elementEditorVisible.value=true;
}
async function openElementVersion(element:StrategyElementSummary):Promise<void>{
 try{
  selectedElement.value=element;elementName.value=element.name;elementDescription.value=element.description||"";
  elementVersions.value=await fetchStrategyElementVersions(element.element_id);
  const latest=elementVersions.value.find(v=>v.version===element.latest_version)??elementVersions.value[0];
  if(!latest)throw new Error("基础元素版本不存在");
  elementEditingVersion.value=latest.version;
  elementExpression.value=(latest.metadata?.source_expression as StrategyExpression | undefined)??latest.expression;
  elementEditorVisible.value=true;
 }catch(e){ElMessage.error(e instanceof Error?e.message:"基础元素版本加载失败");}
}
async function saveElement():Promise<void>{
 if(!elementName.value.trim()||!elementExpression.value){ElMessage.warning("请填写基础元素名称并构建有效表达式");return;}
 elementSaving.value=true;
 try{
  if(selectedElement.value){
   await createStrategyElementVersion(selectedElement.value.element_id,{expression:elementExpression.value,metadata:{change_reason:"通过基础元素管理器发布新版本",editor_parent_version:elementEditingVersion.value}});
   ElMessage.success("基础元素新版本已发布，历史版本保持不变");
  }else{
   await createStrategyElement({name:elementName.value.trim(),description:elementDescription.value,expression:elementExpression.value});
   ElMessage.success("基础元素及首个不可变版本已创建");
  }
  elementEditorVisible.value=false;await load();
 }catch(e){ElMessage.error(e instanceof Error?e.message:"基础元素保存失败");}
 finally{elementSaving.value=false;}
}
async function changeElementStatus(element:StrategyElementSummary,status:"active"|"deprecated"|"archived"):Promise<void>{
 try{
  await ElMessageBox.confirm("状态变更只影响后续新版本引用；已保存策略和历史回放中的展开表达式及哈希不会改变。","确认基础元素状态变更",{type:"warning"});
  await setStrategyElementLifecycle(element.element_id,status,"在策略资产管理中调整基础元素生命周期");
  ElMessage.success("基础元素状态已更新");await load();
 }catch(e){if(e!=="cancel"&&e!=="close")ElMessage.error(e instanceof Error?e.message:"基础元素状态更新失败");}
}
function resetStrategyConfig():void{
 Object.assign(selectionConfig,{target_count:10,min_amount:20000000,min_hist_days:3,min_price:90,max_price:150,max_premium:30,require_stock_linkage:true,market_states:["bull","range"],enabled_rules:["opening_15m_strength","prior_2day_price_volume","macd_acceleration","kdj_bottom_turn","higher_high_higher_low","stock_bond_relative_strength","second_bottom_confirmation"],weights:{amount:0.2,relative_strength:0.2,support:0.15,momentum:0.15,volume:0.1,prior_2day:0.1,structure:0.1}});
 Object.assign(buyConfig,{entry_style:"kdj_node",entry_phases:["PRE","AT","POST"],j_bottom:25,vol_ratio_min:1.25,require_above_ma20:true,require_stock_strong:true});
 Object.assign(sellConfig,{j_top:80,max_hold_bars:24,green_mode:"state",exit_on_index_green:"all",require_break_prev_low:true});
 Object.assign(riskPolicy,{max_trade_loss_pct:2,stop_loss_pct:1.5,max_single_position_pct:15,max_total_position_pct:60,max_portfolio_drawdown_pct:8,max_participation_pct:5,order_valid_minutes:3,lot_size:10});
}
function restoreStrategyConfig(metadata:Record<string,unknown>):void{
 resetStrategyConfig();
 const selection=metadata.selection_config as Record<string,unknown>|undefined;
 if(selection){Object.assign(selectionConfig,selection);if(selection.weights)selectionConfig.weights={...selectionConfig.weights,...selection.weights as Record<string,number>};}
 const buy=metadata.buy_config as Record<string,unknown>|undefined;if(buy)Object.assign(buyConfig,buy);
 const sell=metadata.sell_config as Record<string,unknown>|undefined;if(sell)Object.assign(sellConfig,sell);
 const risk=metadata.risk_policy as Record<string,unknown>|undefined;if(risk)Object.assign(riskPolicy,risk);
}
function buildNativeContract(version:number,validation:Awaited<ReturnType<typeof validateStrategyExpression>>):Record<string,unknown>{
 const common={schema_version:1,source:{system:"strategy_asset_management",strategy_id:strategySourceId.value,version},rule_mappings:[],parity:{exact:0,different:validation.node_dependencies.length+validation.feature_dependencies.length,unsupported:0,status:"not_proven"},required_features:[...validation.feature_dependencies],required_timeframes:[...validation.required_timeframes]};
 if(kind.value==="selection")return {...common,contract_type:"selection_scoring",target_count:10,min_count:10,max_count:10,legacy_pool_size:300,
  filters:{min_amount:selectionConfig.min_amount,min_hist_days:selectionConfig.min_hist_days,min_price:selectionConfig.min_price,max_price:selectionConfig.max_price,max_premium:selectionConfig.max_premium,require_stock_linkage:selectionConfig.require_stock_linkage},
  score_factors:Object.entries(selectionConfig.weights).map(([factor,weight])=>({factor,weight})),
  hard_filters:{enabled:true,min_avg_amount_5d:selectionConfig.min_amount,min_price_premium_pair_price:selectionConfig.max_price,min_price_premium_pair_pct:selectionConfig.max_premium,watch_price_floor:selectionConfig.min_price,watch_premium_pct:selectionConfig.max_premium},
  ranking:{method:"weighted_percentile",order:"score_desc",tie_breakers:["amount_desc","symbol_asc"]},
  required_evidence:["candidate_universe","factor_values","factor_scores","exclusion_reasons","selected_top_10","market_snapshot_id"]};
 if(kind.value==="buy")return {...common,contract_type:"entry_state_machine",timeframes:["5m","15m"],phases:[...buyConfig.entry_phases],parameters:{entry_style:buyConfig.entry_style,j_bottom:buyConfig.j_bottom,vol_ratio_min:buyConfig.vol_ratio_min,require_above_ma20:buyConfig.require_above_ma20,require_stock_strong:buyConfig.require_stock_strong},tranches:[[1,"single_entry"]],states:["WAIT_WINDOW","CONFIRM","BLOCKED"],signal_bar_policy:"completed_bar_only",fill_policy:"next_executable_bar_only"};
 if(kind.value==="sell")return {...common,contract_type:"exit_state_machine",timeframes:["5m","15m","30m"],parameters:{j_top:sellConfig.j_top,max_hold_bars:sellConfig.max_hold_bars,green_mode:sellConfig.green_mode,exit_on_index_green:sellConfig.exit_on_index_green,require_break_prev_low:sellConfig.require_break_prev_low},priority:["risk_reduction","legacy_exit_conditions"],states:["HOLD","EXIT","BLOCKED"]};
 return {...common,contract_type:"risk_policy",limits:{max_trade_loss_pct:riskPolicy.max_trade_loss_pct,max_single_position_pct:riskPolicy.max_single_position_pct,max_total_exposure_pct:riskPolicy.max_total_position_pct,max_participation:riskPolicy.max_participation_pct/100,order_valid_minutes:riskPolicy.order_valid_minutes,lot_size:riskPolicy.lot_size},required_state_fields:["estimated_loss_pct","single_bond_position_pct","total_position_pct","participation_rate"],missing_data_policy:"block_new_entry_allow_risk_reduction"};
}
function strategyMetadata(validation:Awaited<ReturnType<typeof validateStrategyExpression>>,version:number):Record<string,unknown>{
 const metadata:Record<string,unknown>={editor:"strategy-asset-management",validation,native_contract:buildNativeContract(version,validation)};
 if(kind.value==="selection")metadata.selection_config={...selectionConfig,weights:{...selectionConfig.weights},enabled_rules:[...selectionConfig.enabled_rules],market_states:[...selectionConfig.market_states]};
 if(kind.value==="buy")metadata.buy_config={...buyConfig,entry_phases:[...buyConfig.entry_phases]};
 if(kind.value==="sell")metadata.sell_config={...sellConfig};
 if(kind.value==="risk")metadata.risk_policy={...riskPolicy};
 return metadata;
}
function openCreateStrategy():void{
 editorMode.value="create";selectedAsset.value=null;assetVersions.value=[];assetName.value="";assetDescription.value="";expression.value=null;editingVersion.value=null;strategySourceId.value=crypto.randomUUID();resetStrategyConfig();editorVisible.value=true;
}
async function openNewVersion(asset:StrategyAssetSummary):Promise<void>{
 try{
  selectedAsset.value=asset;assetName.value=asset.name;assetDescription.value=asset.description||"";
  assetVersions.value=await fetchStrategyVersions(asset.asset_id);
  const latest=assetVersions.value.find(v=>v.version===asset.latest_version)??assetVersions.value[0];
  if(!latest) throw new Error("策略版本不存在");
  editorMode.value="version";editingVersion.value=latest.version;expression.value=(latest.metadata?.source_expression as StrategyExpression | undefined) ?? latest.expression;
  const contract=latest.metadata?.native_contract as {source?:{strategy_id?:string}}|undefined;
  strategySourceId.value=contract?.source?.strategy_id || asset.asset_id;restoreStrategyConfig(latest.metadata||{});editorVisible.value=true;
 }catch(e){ElMessage.error(e instanceof Error?e.message:"策略版本加载失败");}
}
async function saveStrategy():Promise<void>{
 if(!assetName.value.trim()||!expression.value){ElMessage.warning("请填写策略名称并构建有效表达式");return;}
 if(kind.value==="selection" && Math.abs(Object.values(selectionConfig.weights).reduce((a,b)=>a+b,0)-1)>0.0001){ElMessage.warning("选债因子权重合计必须等于100%");return;}
 if(kind.value==="buy" && !buyConfig.entry_phases.length){ElMessage.warning("买入策略至少选择一个入场相位");return;}
 if(kind.value==="risk" && (riskPolicy.stop_loss_pct>riskPolicy.max_trade_loss_pct || riskPolicy.max_trade_loss_pct>2)){ElMessage.warning("止损比例不得高于单笔风险，单笔最大亏损不得超过2%");return;}
 saving.value=true;
 try{
  const validation=await validateStrategyExpression(expression.value);
  if(!validation.valid){ElMessage.error(validation.issues.map(x=>x.message).join("；")||"策略表达式静态校验未通过");return;}
  if(kind.value==="risk"){
   const required=["is_suspended","is_redeem_risk","bond_amount","remaining_years"];
   const missing=required.filter(key=>!validation.feature_dependencies.includes(key));
   if(missing.length){ElMessage.warning("风控表达式必须显式引用硬风控特征："+missing.join("、"));return;}
  }
  if(kind.value==="selection" && selectionConfig.target_count!==10){ElMessage.warning("选债策略必须固定选择10只");return;}
  const nextVersion=editorMode.value==="create"?1:(editingVersion.value||0)+1;
  const metadata=strategyMetadata(validation,nextVersion);
  if(editorMode.value==="create"){
   const created=await createStrategyAsset({name:assetName.value.trim(),description:assetDescription.value,strategy_type:kind.value,expression:expression.value,metadata});
   selectedAsset.value=created.asset;ElMessage.success("策略及首个不可变版本已创建");
  }else if(selectedAsset.value){
   await createStrategyVersion(selectedAsset.value.asset_id,{expression:expression.value,metadata:{...metadata,change_reason:"通过策略管理器创建的新版本",editor_parent_version:editingVersion.value}});
   ElMessage.success("新策略版本已创建，历史版本保留");
  }
  editorVisible.value=false;await load();
 }catch(e){ElMessage.error(e instanceof Error?e.message:"策略保存失败");}
 finally{saving.value=false;}
}
async function changeAssetStatus(asset:StrategyAssetSummary,status:"active"|"deprecated"|"archived"):Promise<void>{
 try{
  await ElMessageBox.confirm(status==="active"?"恢复后可用于新策略套餐和新版本引用。":"状态变更后不允许追加新版本或加入新套餐；历史引用和回测记录保留。","确认策略资产状态变更",{type:"warning"});
  await setStrategyAssetLifecycle(asset.asset_id,status,status==="archived"?"从策略资产管理中归档":"停止继续使用该策略版本");
  ElMessage.success("策略资产状态已更新");await load();
 }catch(e){if(e!=="cancel"&&e!=="close")ElMessage.error(e instanceof Error?e.message:"状态更新失败");}
}
async function inspectAsset(asset:StrategyAssetSummary):Promise<void>{
 selectedAsset.value=asset;
 try{assetVersions.value=await fetchStrategyVersions(asset.asset_id);}catch(e){ElMessage.error(e instanceof Error?e.message:"版本历史加载失败");}
}
async function changeSuiteStatus(suite:StrategySuiteRecord,status:"active"|"archived"):Promise<void>{
 try{
  await ElMessageBox.confirm(status==="active"?"恢复后可继续追加套餐版本。":"归档后不能追加套餐版本，但历史审批、快照和运行记录仍保留。","确认套餐状态变更",{type:"warning"});
  await setStrategySuiteLifecycle(suite.suite_id,status,"从策略套餐管理中归档");
  ElMessage.success("策略套餐状态已更新");await load();
 }catch(e){if(e!=="cancel"&&e!=="close")ElMessage.error(e instanceof Error?e.message:"套餐状态更新失败");}
}
async function openSuiteEditor(suite?:StrategySuiteRecord):Promise<void>{
 if(suite?.lifecycle_status==="archived"){ElMessage.warning("已归档套餐不能编辑");return;}
 suiteName.value=suite?.name||"";suiteId.value=suite?.suite_id||"";
 suiteBindings.value={selection:{asset_id:"",version:0,content_hash:""},buy:{asset_id:"",version:0,content_hash:""},sell:{asset_id:"",version:0,content_hash:""},risk:{asset_id:"",version:0,content_hash:""}};
 try{
  const kindsList:StrategyKind[]=["selection","buy","sell","risk"];
  const pairs=await Promise.all(kindsList.map(async k=>[k,await fetchStrategyAssets(k)] as const));
  options.value=Object.fromEntries(pairs) as Record<StrategyKind,StrategyAssetSummary[]>;
  if(suite?.suite_id && suite.latest_version){
   const version=await fetchSuiteVersion(suite.suite_id,suite.latest_version);
   for(const k of kindsList){
    const ref=version.bindings?.[k];if(!ref)continue;
    const history=await fetchStrategyVersions(ref.asset_id);versionsByKind.value[k]=history;
    suiteBindings.value[k]={asset_id:ref.asset_id,version:ref.version,content_hash:ref.content_hash};
   }
  }else versionsByKind.value={selection:[],buy:[],sell:[],risk:[]};
  suiteEditorVisible.value=true;
 }catch(e){ElMessage.error(e instanceof Error?e.message:"套餐策略列表加载失败");}
}
async function fetchSuiteVersion(id:string,version:number):Promise<StrategySuiteRecord>{
 const {apiGet}=await import("@/api/http");
 const r=await apiGet<{ok:boolean;suite:StrategySuiteRecord}>(`/api/v2/strategy/suites/${encodeURIComponent(id)}/versions/${version}`);
 if(!r.ok)throw new Error("套餐版本加载失败");return r.suite;
}
async function chooseAsset(k:StrategyKind,id:string):Promise<void>{
 suiteBindings.value[k]={asset_id:id,version:0,content_hash:""};versionsByKind.value[k]=[];
 if(!id)return;
 const rows=await fetchStrategyVersions(id);versionsByKind.value[k]=rows;
 const latest=rows[0];if(latest)suiteBindings.value[k]={asset_id:id,version:latest.version,content_hash:latest.content_hash};
}
function chooseVersion(k:StrategyKind,version:number):void{
 const row=versionsByKind.value[k].find(v=>v.version===version);
 suiteBindings.value[k]={...suiteBindings.value[k],version,content_hash:row?.content_hash||""};
}
async function saveSuite():Promise<void>{
 const kindsList:StrategyKind[]=["selection","buy","sell","risk"];
 if(!suiteName.value.trim()){ElMessage.warning("请填写套餐名称");return;}
 for(const k of kindsList){const b=suiteBindings.value[k];if(!b.asset_id||!b.version||!b.content_hash){ElMessage.warning("四类策略必须分别选择准确的策略和版本");return;}}
 saving.value=true;
 try{
  if(suiteId.value) await createStrategySuiteVersion(suiteId.value,{bindings:suiteBindings.value});
  else await createStrategySuite({name:suiteName.value.trim(),bindings:suiteBindings.value});
  ElMessage.success(suiteId.value?"新套餐版本已创建":"策略套餐已创建");suiteEditorVisible.value=false;await load();
 }catch(e){ElMessage.error(e instanceof Error?e.message:"套餐保存失败");}
 finally{saving.value=false;}
}

async function scanStrategyFiles(): Promise<void> {
 fileScanLoading.value = true;
 try {
  fileScan.value = await scanStrategyDataFiles();
  fileScanVisible.value = true;
  if (!fileScan.value.database_available) ElMessage.warning("未找到 V2 策略数据库；扫描仅完成文件格式校验，暂不能计算数据库差异或导入。");
  else ElMessage.success("策略文件扫描完成：" + fileScan.value.summary.ready_count + " 个可导入文件");
 } catch (error) {
  ElMessage.error(error instanceof Error ? error.message : "策略文件扫描失败");
 } finally { fileScanLoading.value = false; }
}
async function applyStrategyFile(fileName: string): Promise<void> {
 try {
  await ElMessageBox.confirm(
   "将通过版本化导入器写入 V2 数据库。新增资产会创建首版；内容变化会追加不可变版本；历史版本不会覆盖。请先核对文件 SHA256 和策略差异。",
   "确认导入策略文件：" + fileName,
   { type: "warning", confirmButtonText: "确认导入" },
  );
  fileImporting.value = fileName;
  const report = await importStrategyDataFile(fileName);
  ElMessage.success("策略文件导入完成：" + String(report.status || "applied"));
  await scanStrategyFiles();
  await load();
 } catch (error) {
  if (error !== "cancel" && error !== "close") ElMessage.error(error instanceof Error ? error.message : "策略文件导入失败");
 } finally { fileImporting.value = ""; }
}

async function migrateLegacyCombinations():Promise<void>{
 try{
  await ElMessageBox.confirm("执行完整 V1→V2 迁移批次：导入 Fusion、Paper Presets、StrategySet 历史版本、Strategy Lab 研究定义、四类历史策略定义，并归档 RS 运行/订单/成交/持仓/回测/复盘/选债快照及其引用关系。V1 数据库只读；V2 仅新增不可变迁移记录；所有迁移资产保持 blocked，不会开放交易或回测执行。该操作可能需要较长时间。","确认完整历史迁移",{type:"warning",confirmButtonText:"执行完整迁移"});
  migrationBusy.value=true;
  const result=await runV1MigrationBatch();
  migrationSummary.value=result;
  const reconciled=result.reconciliation.all_sources_accounted && result.reconciliation.history_archive_verified;
  ElMessage[reconciled?"success":"warning"](reconciled?"源记录与历史归档数量已对账；语义等价仍未验收。":"迁移批次已返回，但存在未对账项目，请查看明细。");
  await load();
 }catch(e){if(e!=="cancel"&&e!=="close")ElMessage.error(e instanceof Error?e.message:"V1完整历史迁移失败");}
 finally{migrationBusy.value=false;}
}
async function changeNodeStatus(node:StrategyNodeSummary):Promise<void>{
 const status=node.status==="deprecated"?"published":"deprecated";
 try{
  await ElMessageBox.confirm("废弃后不能用于新策略表达式；已发布策略版本和历史回放仍保留。","确认基础元素状态变更",{type:"warning"});
  await setStrategyNodeLifecycle(node.nodeId,node.version,status,"在基础元素目录中调整节点生命周期");
  ElMessage.success(status==="deprecated"?"基础元素已废弃":"基础元素已恢复");await load();
 }catch(e){if(e!=="cancel"&&e!=="close")ElMessage.error(e instanceof Error?e.message:"基础元素状态更新失败");}
}
function setLayer(value:Layer):void{layer.value=value;}
function layerTitle():string{return layer.value==="elements"?"基础元素":layer.value==="strategies"?"策略资产":"策略套餐";}
</script>

<template>
 <main class="asset-manager">
  <header class="page-head"><div><div class="eyebrow">STRATEGY ASSET CENTER</div><h1>策略资产管理</h1><p>基础元素 → 四类策略 → 策略套餐。三层资产独立管理，版本固定引用。</p></div>
   <el-tag type="success" effect="plain">V2 统一入口</el-tag>
  </header>
  <nav class="layer-nav">
   <button v-for="item in layerItems" :key="item.key" :class="{active:layer===item.key}" @click="setLayer(item.key)">
    <b>{{item.label}}</b><small>{{item.desc}}</small>
   </button>
  </nav>
  <section class="list-panel">
   <div class="list-head"><div><h2>{{layerTitle()}}列表</h2><p v-if="layer==='elements'">基础节点是后端受信任的版本化执行定义；本页只管理可用目录和状态查看，不提供在线修改执行代码。</p><p v-else-if="layer==='strategies'">按策略类别管理资产；编辑会追加不可变版本，不覆盖已使用版本。</p><p v-else>管理套餐及其四类策略的版本绑定。</p></div>
    <div class="actions"><el-input v-model="query" clearable placeholder="搜索名称、标识或说明" @keyup.enter="load" style="width:260px"/><el-button @click="load" :loading="loading">查询</el-button>
     <el-button v-if="layer==='elements'" type="primary" @click="openCreateElement">新增复合元素</el-button>
     <el-button v-if="layer==='strategies'" plain :loading="fileScanLoading" @click="scanStrategyFiles">扫描策略文件</el-button>
     <el-button v-if="layer==='strategies'" type="primary" @click="openCreateStrategy">新增策略</el-button>
     <el-button v-if="layer==='suites'" plain :loading="migrationBusy" @click="migrateLegacyCombinations">执行 V1 完整历史迁移</el-button>
     <el-button v-if="layer==='suites'" type="primary" @click="openSuiteEditor()">新增套餐</el-button>
    </div>
   </div>
   <el-card v-if="layer==='suites' && migrationSummary" class="migration-report" shadow="never">
    <template #header><div class="report-head"><strong>V1 → V2 迁移对账结果</strong><el-tag type="warning">执行权限关闭 · 语义未验收</el-tag></div></template>
    <div class="report-grid">
     <div><span>策略源记录</span><b>{{migrationSummary.reconciliation.expected_strategy_sources}}</b></div>
     <div><span>已登记清单</span><b>{{migrationSummary.reconciliation.manifested_strategy_sources}}</b></div>
     <div><span>历史源记录</span><b>{{migrationSummary.reconciliation.history_expected}}</b></div>
     <div><span>历史归档清单</span><b>{{migrationSummary.reconciliation.history_manifested}}</b></div>
     <div><span>原生阻断导入</span><b>{{migrationSummary.reconciliation.imported_blocked}}</b></div>
     <div><span>去重别名</span><b>{{migrationSummary.reconciliation.deduplicated_alias}}</b></div>
     <div><span>仅归档阻断</span><b>{{migrationSummary.reconciliation.archived_only_blocked}}</b></div>
     <div><span>排除记录</span><b>{{migrationSummary.reconciliation.excluded}}</b></div>
     <div><span>已解析引用（含仅归档）</span><b>{{migrationSummary.reconciliation.historical_link_reconciliation.linked_reference_count}}</b></div>
     <div><span>仅归档引用</span><b>{{migrationSummary.reconciliation.historical_link_reconciliation.archived_only_reference_count}}</b></div>
     <div><span>未解析策略引用</span><b>{{migrationSummary.reconciliation.historical_link_reconciliation.unresolved_reference_count}}</b></div>
     <div><span>未绑定历史记录</span><b>{{migrationSummary.reconciliation.historical_link_reconciliation.unbound_record_count}}</b></div>
    </div>
    <el-alert :type="migrationSummary.reconciliation.all_sources_accounted && migrationSummary.reconciliation.history_archive_verified ? 'success':'warning'" :closable="false" :title="migrationSummary.reconciliation.all_sources_accounted ? '源版本均已在迁移清单中得到解释（含仅归档记录）' : '仍有源版本未完成迁移清单对账'"/>
    <el-alert :type="migrationSummary.reconciliation.all_historical_links_resolved ? 'success':'warning'" :closable="false" :title="migrationSummary.reconciliation.all_historical_links_resolved ? '显式历史策略引用和成交关系均已解析' : '仍有历史策略引用或成交关系未解析'"/>
    <el-alert type="info" :closable="false" title="数量对账不等于交易语义等价。所有迁移资产仍不可执行；需完成 V1/V2 同输入回放、成交和 FIFO 账本对照后才能申请验收。"/>
   </el-card>
   <div v-if="layer==='strategies'" class="kind-filter"><el-radio-group v-model="kind"><el-radio-button v-for="k in kinds" :key="k.value" :value="k.value">{{k.label}}</el-radio-button></el-radio-group></div>
   <el-table v-if="layer==='elements'" :data="visibleElements" v-loading="loading" stripe>
    <el-table-column prop="name" label="自定义元素" min-width="180"/><el-table-column prop="element_id" label="元素ID" min-width="220"/><el-table-column prop="latest_version" label="最新版本" width="100"/><el-table-column prop="status" label="状态" width="100"/><el-table-column prop="updated_at" label="更新时间" min-width="180"/>
    <el-table-column label="操作" width="230"><template #default="{row}"><el-button link type="primary" @click="openElementVersion(row)">版本/编辑</el-button><el-button link type="primary" :disabled="row.status!=='active'" @click="openElementVersion(row)">发布新版本</el-button><el-button link type="danger" :disabled="row.status!=='active'" @click="changeElementStatus(row,'deprecated')">废弃</el-button><el-button link type="warning" :disabled="row.status==='archived'" @click="changeElementStatus(row,'archived')">归档</el-button><el-button v-if="row.status!=='active'" link type="success" @click="changeElementStatus(row,'active')">恢复</el-button></template></el-table-column>
   </el-table>
   <el-table v-if="layer==='elements'" :data="visibleNodes" v-loading="loading" stripe @row-click="selectedNode=$event;nodeDialogVisible=true">
    <el-table-column prop="title" label="元素名称" min-width="180"/><el-table-column prop="nodeId" label="标识" min-width="220"/><el-table-column prop="category" label="分类" width="130"/><el-table-column prop="version" label="版本" width="80"/><el-table-column prop="outputType" label="输出类型" width="100"/><el-table-column prop="outputUnit" label="单位" width="110"/><el-table-column prop="status" label="状态" width="100"/><el-table-column prop="testStatus" label="验证状态" width="100"/>
    <el-table-column label="操作" width="170"><template #default="{row}"><el-button link type="primary" @click.stop="selectedNode=row;nodeDialogVisible=true">查看</el-button><el-button link :type="row.status==='deprecated'?'success':'danger'" @click.stop="changeNodeStatus(row)">{{row.status==='deprecated'?'恢复':'废弃'}}</el-button></template></el-table-column>
   </el-table>
   <el-table v-else-if="layer==='strategies'" :data="visibleAssets" v-loading="loading" stripe @row-click="inspectAsset">
    <el-table-column prop="name" label="策略名称" min-width="180"/><el-table-column prop="asset_id" label="策略ID" min-width="230"/><el-table-column label="类别" width="110"><template #default>{{kinds.find(k=>k.value===kind)?.label}}</template></el-table-column><el-table-column prop="latest_version" label="最新版本" width="100"/><el-table-column prop="status" label="状态" width="100"/><el-table-column prop="updated_at" label="更新时间" min-width="180"/>
    <el-table-column label="操作" width="190"><template #default="{row}"><el-button link type="primary" @click.stop="inspectAsset(row)">详情/版本</el-button><el-button link type="primary" :disabled="row.status !== 'active'" @click.stop="openNewVersion(row)">编辑并发布新版本</el-button><el-button link type="danger" :disabled="row.status !== 'active'" @click.stop="changeAssetStatus(row, 'deprecated')">废弃</el-button><el-button link type="danger" :disabled="row.status !== 'active'" @click.stop="changeAssetStatus(row, 'archived')">归档</el-button><el-button v-if="row.status !== 'active'" link type="success" @click.stop="changeAssetStatus(row, 'active')">恢复</el-button></template></el-table-column>
   </el-table>
   <el-table v-else :data="visibleSuites" v-loading="loading" stripe>
    <el-table-column prop="name" label="套餐名称" min-width="180"/><el-table-column prop="suite_id" label="套餐ID" min-width="230"/><el-table-column prop="latest_version" label="最新版本" width="100"/><el-table-column prop="status" label="审批状态" width="110"/><el-table-column prop="lifecycle_status" label="资产状态" width="110"/><el-table-column prop="updated_at" label="更新时间" min-width="180"/>
    <el-table-column label="操作" width="160"><template #default="{row}"><el-button link type="primary" :disabled="row.lifecycle_status === 'archived'" @click="openSuiteEditor(row)">编辑并发布新版本</el-button><el-button v-if="row.lifecycle_status !== 'archived'" link type="danger" @click="changeSuiteStatus(row, 'archived')">归档</el-button><el-button v-else link type="success" @click="changeSuiteStatus(row, 'active')">恢复</el-button></template></el-table-column>
   </el-table>
   <el-empty v-if="!loading && ((layer==='elements'&&!visibleNodes.length&&!visibleElements.length)||(layer==='strategies'&&!visibleAssets.length)||(layer==='suites'&&!visibleSuites.length))" description="没有符合条件的记录"/>
  </section>


  <el-dialog v-model="fileScanVisible" title="策略数据文件扫描与数据库差异" width="min(1080px,96vw)" top="5vh" destroy-on-close>
   <template v-if="fileScan">
    <el-alert type="info" :closable="false" :title="'扫描目录：'+fileScan.directory+'；扫描只读，不会修改数据库。导入仅使用专用版本化导入器。'" />
    <div class="report-grid mt">
     <div><span>发现文件</span><b>{{fileScan.summary.file_count}}</b></div>
     <div><span>可导入</span><b>{{fileScan.summary.ready_count}}</b></div>
     <div><span>格式错误</span><b>{{fileScan.summary.invalid_count}}</b></div>
     <div><span>身份冲突</span><b>{{fileScan.summary.conflict_count}}</b></div>
     <div><span>数据库异常</span><b>{{fileScan.summary.database_error_count}}</b></div>
     <div><span>数据库不可用</span><b>{{fileScan.summary.database_unavailable_count}}</b></div>
    </div>
    <el-alert v-if="!fileScan.database_available" type="warning" :closable="false" title="V2 数据库不存在或不可访问。为避免扫描阶段创建数据库，当前只校验文件，未计算数据库差异。" />
    <el-table :data="fileScan.files" stripe size="small" max-height="480">
     <el-table-column prop="file_name" label="文件" min-width="180" />
     <el-table-column prop="namespace" label="命名空间" min-width="170" />
     <el-table-column prop="strategy_count" label="策略数" width="80" />
     <el-table-column label="数据库差异" min-width="230">
      <template #default="{row}">
       <span v-if="row.status==='invalid'" class="error-text">文件格式/契约错误</span>
       <span v-else-if="row.status==='conflict'" class="error-text">数据库身份冲突</span>
       <span v-else-if="row.status==='database_error'" class="error-text">数据库差异读取失败</span>
       <span v-else-if="row.status==='database_unavailable'">数据库不可用</span>
       <span v-else>新增 {{row.counts.create_asset}} · 新版本 {{row.counts.append_version}} · 已存在 {{row.counts.already_present}}</span>
      </template>
     </el-table-column>
     <el-table-column label="文件 SHA256" min-width="230"><template #default="{row}"><el-tooltip :content="row.file_sha256||row.error||''"><span class="hash-text">{{row.file_sha256||row.error||'—'}}</span></el-tooltip></template></el-table-column>
     <el-table-column label="操作" width="110" fixed="right">
      <template #default="{row}"><el-button v-if="row.status==='ready'" link type="primary" :loading="fileImporting===row.file_name" :disabled="!!fileImporting" @click="applyStrategyFile(row.file_name)">确认导入</el-button><el-tag v-else type="danger">不可导入</el-tag></template>
     </el-table-column>
    </el-table>
    <el-collapse v-if="fileScan.files.some(row=>row.status==='ready')" class="mt">
     <el-collapse-item v-for="file in fileScan.files.filter(row=>row.status==='ready')" :key="file.file_name" :title="file.file_name+' · 策略明细'">
      <el-table :data="file.plan" size="small">
       <el-table-column prop="strategy_id" label="策略 ID" min-width="260" />
       <el-table-column label="计划动作" width="120"><template #default="{row}">{{row.action==='create_asset'?'新增资产':row.action==='append_version'?'追加新版本':'内容已存在'}}</template></el-table-column>
       <el-table-column prop="current_version" label="当前版本" width="100" />
      </el-table>
     </el-collapse-item>
    </el-collapse>
   </template>
   <template #footer><el-button @click="fileScanVisible=false">关闭</el-button><el-button :loading="fileScanLoading" @click="scanStrategyFiles">重新扫描</el-button></template>
  </el-dialog>

  <el-dialog v-model="elementEditorVisible" :title="selectedElement?'基于历史版本发布基础元素新版本':'新增受控复合基础元素'" width="min(1120px,96vw)" top="3vh" destroy-on-close>
   <el-form label-position="top"><div class="meta-grid"><el-form-item label="元素名称"><el-input v-model="elementName" maxlength="80" :disabled="!!selectedElement"/></el-form-item><el-form-item label="元素说明"><el-input v-model="elementDescription" maxlength="240"/></el-form-item></div></el-form>
   <el-alert type="info" :closable="false" title="仅允许引用已发布节点、特征和其他已发布复合元素。服务端会展开依赖并执行类型、单位、时间周期、预热和节点契约校验；不会执行用户提交的代码。发布后版本不可修改。"/>
   <el-table v-if="elementVersions.length" :data="elementVersions" size="small" stripe>
    <el-table-column prop="version" label="历史版本" width="90"/><el-table-column prop="content_hash" label="内容哈希" min-width="260"/><el-table-column prop="created_at" label="发布时间" min-width="180"/>
   </el-table>
   <ExpressionBuilder :nodes="nodes" :features="features" :elements="elements" :initial-expression="elementExpression" @update:expression="elementExpression=$event"/>
   <template #footer><el-button @click="elementEditorVisible=false">取消</el-button><el-button type="primary" :loading="elementSaving" @click="saveElement">校验并发布不可变版本</el-button></template>
  </el-dialog>

  <el-dialog v-model="nodeDialogVisible" title="基础元素详情" width="min(760px,94vw)" destroy-on-close>
   <template v-if="selectedNode"><el-descriptions :column="2" border><el-descriptions-item label="名称">{{selectedNode.title}}</el-descriptions-item><el-descriptions-item label="版本">{{selectedNode.version}}</el-descriptions-item><el-descriptions-item label="节点标识">{{selectedNode.nodeId}}</el-descriptions-item><el-descriptions-item label="分类">{{selectedNode.category}}</el-descriptions-item><el-descriptions-item label="输出类型">{{selectedNode.outputType}}</el-descriptions-item><el-descriptions-item label="输出单位">{{selectedNode.outputUnit}}</el-descriptions-item><el-descriptions-item label="公式" :span="2">{{selectedNode.formula}}</el-descriptions-item><el-descriptions-item label="说明" :span="2">{{selectedNode.description}}</el-descriptions-item><el-descriptions-item label="所需周期">{{selectedNode.requiredTimeframes.join(' / ')}}</el-descriptions-item><el-descriptions-item label="预热Bar">{{selectedNode.warmupBars}}</el-descriptions-item></el-descriptions><el-alert class="mt" type="info" :closable="false" title="节点执行器属于后端受信任代码。在线修改/删除会改变历史策略语义，因此通过新增代码版本发布、旧版本废弃的治理流程管理；不允许从前端编辑执行器公式。"/></template>
  </el-dialog>

  <el-dialog v-model="editorVisible" :title="editorMode==='create'?'独立策略构建':'基于历史版本构建新策略版本'" width="min(1120px,96vw)" top="3vh" destroy-on-close>
   <el-form label-position="top"><div class="meta-grid"><el-form-item label="策略名称"><el-input v-model="assetName" maxlength="80" :disabled="editorMode==='version'"/></el-form-item><el-form-item label="策略类别"><el-select v-model="kind" :disabled="editorMode==='version'"><el-option v-for="k in kinds" :key="k.value" :label="k.label" :value="k.value"/></el-select></el-form-item></div><el-form-item label="策略说明"><el-input v-model="assetDescription" type="textarea" :rows="2"/></el-form-item></el-form>
   <el-alert v-if="editorMode==='version'" type="warning" :closable="false" :title="'正在以 v'+editingVersion+' 为基准追加版本；原版本不会被修改。请确认表达式内容后保存。'"/>
   <section v-if="kind==='selection'" class="policy-panel">
    <h3>选债策略配置（固定选出10只）</h3>
    <div class="policy-grid">
     <label>最低日成交额<el-input-number v-model="selectionConfig.min_amount" :min="0" :step="1000000"/></label>
     <label>最低历史天数<el-input-number v-model="selectionConfig.min_hist_days" :min="1" :max="250"/></label>
     <label>最低价格<el-input-number v-model="selectionConfig.min_price" :min="1" :max="300"/></label>
     <label>最高价格<el-input-number v-model="selectionConfig.max_price" :min="1" :max="500"/></label>
     <label>最高溢价率 %<el-input-number v-model="selectionConfig.max_premium" :min="0" :max="200"/></label>
    </div>
    <el-checkbox v-model="selectionConfig.require_stock_linkage">必须具备正股联动证据</el-checkbox>
    <div><b>允许市场状态</b><el-checkbox-group v-model="selectionConfig.market_states"><el-checkbox value="bull">上涨</el-checkbox><el-checkbox value="range">震荡</el-checkbox><el-checkbox value="bear">下跌</el-checkbox></el-checkbox-group></div>
    <div><b>启用评分规则</b><el-checkbox-group v-model="selectionConfig.enabled_rules"><el-checkbox v-for="rule in selectionRuleDefinitions" :key="rule.key" :value="rule.key">{{rule.label}}</el-checkbox></el-checkbox-group></div>
    <div class="policy-grid">
     <label>成交额权重<el-input-number v-model="selectionConfig.weights.amount" :min="0" :max="1" :step="0.05"/></label>
     <label>相对强弱权重<el-input-number v-model="selectionConfig.weights.relative_strength" :min="0" :max="1" :step="0.05"/></label>
     <label>支撑权重<el-input-number v-model="selectionConfig.weights.support" :min="0" :max="1" :step="0.05"/></label>
     <label>动量权重<el-input-number v-model="selectionConfig.weights.momentum" :min="0" :max="1" :step="0.05"/></label>
     <label>量能权重<el-input-number v-model="selectionConfig.weights.volume" :min="0" :max="1" :step="0.05"/></label>
     <label>前两日量价权重<el-input-number v-model="selectionConfig.weights.prior_2day" :min="0" :max="1" :step="0.05"/></label>
     <label>结构权重<el-input-number v-model="selectionConfig.weights.structure" :min="0" :max="1" :step="0.05"/></label>
    </div>
    <el-alert type="info" :closable="false" title="因子权重总和必须为100%。候选池、因子值、排除原因和最终10只名单由服务端生成并绑定行情快照。规则开关与市场状态会进入不可变版本；未映射为可验证特征/AST的规则不能视为已具备执行等价性。"/>
   </section>
   <section v-else-if="kind==='buy'" class="policy-panel">
    <h3>买入策略参数</h3>
    <div class="policy-grid">
     <label>入场风格<el-select v-model="buyConfig.entry_style"><el-option label="KDJ节点" value="kdj_node"/><el-option label="超跌反弹" value="oversold_rebound"/></el-select></label>
     <label>J值底部阈值<el-input-number v-model="buyConfig.j_bottom" :min="0" :max="50"/></label>
     <label>量比下限<el-input-number v-model="buyConfig.vol_ratio_min" :min="0.1" :max="10" :step="0.05"/></label>
    </div>
    <el-checkbox-group v-model="buyConfig.entry_phases"><el-checkbox value="PRE">窗口前</el-checkbox><el-checkbox value="AT">窗口内</el-checkbox><el-checkbox value="POST">窗口后</el-checkbox></el-checkbox-group>
    <el-checkbox v-model="buyConfig.require_above_ma20">要求站上MA20</el-checkbox><el-checkbox v-model="buyConfig.require_stock_strong">要求正股走强</el-checkbox>
    <el-alert type="info" :closable="false" title="信号只读取已完成5m/15m Bar，成交必须落在下一可执行Bar。"/>
   </section>
   <section v-else-if="kind==='sell'" class="policy-panel">
    <h3>卖出策略参数</h3>
    <div class="policy-grid">
     <label>J值顶部阈值<el-input-number v-model="sellConfig.j_top" :min="50" :max="100"/></label>
     <label>最大持有Bar数<el-input-number v-model="sellConfig.max_hold_bars" :min="1" :max="500"/></label>
     <label>指数转弱处理<el-select v-model="sellConfig.exit_on_index_green"><el-option label="全部退出" value="all"/><el-option label="分级减仓" value="partial"/></el-select></label>
    </div>
    <el-checkbox v-model="sellConfig.require_break_prev_low">跌破前一根5m低点时退出</el-checkbox>
   </section>
   <section v-else class="policy-panel">
    <h3>风控硬约束</h3>
    <div class="policy-grid">
     <label>单笔最大亏损 %<el-input-number v-model="riskPolicy.max_trade_loss_pct" :min="0.1" :max="2" :step="0.1"/></label>
     <label>止损触发比例 %<el-input-number v-model="riskPolicy.stop_loss_pct" :min="0.1" :max="riskPolicy.max_trade_loss_pct" :step="0.1"/></label>
     <label>单债仓位上限 %<el-input-number v-model="riskPolicy.max_single_position_pct" :min="1" :max="30"/></label>
     <label>总仓位上限 %<el-input-number v-model="riskPolicy.max_total_position_pct" :min="1" :max="80"/></label>
     <label>组合回撤上限 %<el-input-number v-model="riskPolicy.max_portfolio_drawdown_pct" :min="1" :max="10"/></label>
     <label>最大成交参与率 %<el-input-number v-model="riskPolicy.max_participation_pct" :min="0.1" :max="30"/></label>
     <label>订单有效分钟<el-input-number v-model="riskPolicy.order_valid_minutes" :min="1" :max="60"/></label>
     <label>最小交易手数<el-input-number v-model="riskPolicy.lot_size" :min="1" :max="100"/></label>
    </div>
    <el-alert type="warning" :closable="false" title="风控表达式还必须显式引用：停牌、强赎风险、成交额和剩余期限四类硬风控特征。"/>
   </section>
   <ExpressionBuilder :nodes="nodes" :features="features" :elements="elements" :initial-expression="expression" @update:expression="expression=$event"/>
   <template #footer><el-button @click="editorVisible=false">取消</el-button><el-button type="primary" :loading="saving" @click="saveStrategy">校验并保存不可变版本</el-button></template>
  </el-dialog>

  <el-dialog v-model="suiteEditorVisible" :title="suiteId?'编辑套餐并生成新版本':'新增策略套餐'" width="min(920px,94vw)" top="4vh" destroy-on-close>
   <el-form label-position="top"><el-form-item label="套餐名称"><el-input v-model="suiteName" maxlength="80" :disabled="!!suiteId"/></el-form-item>
    <div v-for="k in kinds" :key="k.value" class="binding-row"><div><b>{{k.label}}</b><small>仅显示该类别策略，服务端保存时会再次核验类别、版本和内容哈希。</small></div>
     <el-select :model-value="suiteBindings[k.value].asset_id" filterable clearable placeholder="选择策略资产" @change="chooseAsset(k.value,$event)"><el-option v-for="a in options[k.value]" :key="a.asset_id" :label="a.name+' · v'+a.latest_version" :value="a.asset_id"/></el-select>
     <el-select :model-value="suiteBindings[k.value].version||undefined" :disabled="!suiteBindings[k.value].asset_id" placeholder="选择精确版本" @change="chooseVersion(k.value,$event)"><el-option v-for="v in versionsByKind[k.value]" :key="v.version" :label="'v'+v.version+' · '+v.content_hash.slice(0,10)" :value="v.version"/></el-select>
    </div>
   </el-form>
   <el-alert type="info" :closable="false" title="套餐保存会生成新的不可变版本。已有套餐和历史运行快照不会被覆盖。"/>
   <template #footer><el-button @click="suiteEditorVisible=false">取消</el-button><el-button type="primary" :loading="saving" @click="saveSuite">校验四类策略并保存</el-button></template>
  </el-dialog>
 </main>
</template>

<style scoped>
.asset-manager{display:flex;flex-direction:column;gap:16px;min-width:0}.page-head,.list-head{display:flex;justify-content:space-between;align-items:center;gap:16px}.page-head h1{margin:4px 0;font-size:22px}.page-head p,.list-head p{margin:0;color:var(--el-text-color-secondary);font-size:12px}.eyebrow{font-size:10px;letter-spacing:1.5px;color:var(--el-color-primary)}.layer-nav{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}.layer-nav button{display:flex;flex-direction:column;gap:6px;text-align:left;padding:15px;border:1px solid var(--el-border-color);border-radius:9px;background:var(--el-bg-color);color:var(--el-text-color-primary);cursor:pointer}.layer-nav button.active{border-color:var(--el-color-primary);background:var(--el-color-primary-light-9)}.layer-nav small,.binding-row small{color:var(--el-text-color-secondary);font-size:11px}.list-panel{padding:16px;border:1px solid var(--el-border-color);border-radius:10px;background:var(--el-bg-color)}.list-head{margin-bottom:14px}.list-head h2{margin:0 0 5px;font-size:16px}.actions{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.kind-filter{margin-bottom:12px}.binding-row{display:grid;grid-template-columns:minmax(150px,.8fr) minmax(220px,1fr) minmax(180px,.7fr);gap:12px;align-items:center;padding:12px 0;border-bottom:1px solid var(--el-border-color-lighter)}.binding-row>div{display:flex;flex-direction:column;gap:5px}.meta-grid{display:grid;grid-template-columns:1fr 1fr;gap:12px}.policy-panel{display:flex;flex-direction:column;gap:12px;margin:14px 0;padding:14px;border:1px solid var(--el-border-color);border-radius:8px}.policy-panel h3{margin:0;font-size:14px}.policy-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}.policy-grid label{display:flex;flex-direction:column;gap:6px;font-size:12px;color:var(--el-text-color-secondary)}.mt{margin-top:14px}.migration-report{margin:12px 0}.report-head{display:flex;align-items:center;justify-content:space-between;gap:12px}.report-grid{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:10px;margin-bottom:14px}.report-grid>div{display:flex;flex-direction:column;gap:5px;padding:10px;border:1px solid var(--el-border-color-lighter);border-radius:8px}.report-grid span{font-size:11px;color:var(--el-text-color-secondary)}.report-grid b{font-size:18px;font-variant-numeric:tabular-nums}.hash-text{display:block;max-width:210px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-family:monospace;font-size:11px}.error-text{color:var(--el-color-danger)}@media(max-width:900px){.report-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.report-head{align-items:flex-start;flex-direction:column}}@media(max-width:900px){.page-head,.list-head{align-items:flex-start;flex-direction:column}.binding-row{grid-template-columns:1fr}.layer-nav{grid-template-columns:1fr} .meta-grid,.policy-grid{grid-template-columns:1fr}}
</style>
