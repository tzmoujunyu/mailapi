"""Read-only adapters for verified supplier price sources; never call models."""
from collections import defaultdict
from decimal import Decimal
from html.parser import HTMLParser
import json
import re

import httpx

from .api_operations import ApiOperationsError, decimal, normalize_rule


AUTODL = 'https://www.autodl.art/api/v1/mllm/model/list'
QIANWEN = 'https://platform.qianwenai.com/docs/developer-guides/getting-started/model-prices'
MAX_BYTES = 8*1024*1024


def autodl_rule(row):
    kind=row.get('price_type')
    config=row.get('price_config')
    if not isinstance(config,dict):raise ApiOperationsError('AutoDL 报价格式变化，已保留原报价',502)
    mapping={'input_price':'input','output_price':'output','input_cached_price':'cache_read',
             'cache_read_price':'cache_read','cache_creation_5m_price':'cache_write_5m','cache_creation_1h_price':'cache_write_1h'}
    def rates(value):
        if not isinstance(value,dict):raise ApiOperationsError('AutoDL Token 单价格式变化',502)
        # Verified against the supplier's public formatter (raw units / 1000).
        result={target:str(decimal(value[name])/1000) for name,target in mapping.items() if name in value}
        if not {'input','output'}<=set(result):raise ApiOperationsError('AutoDL 输入或输出价格缺失',502)
        return result
    note='公开原价；会员／账号专属价格请核对后确认。'
    if kind in {'simple_token','anthropic_token'}:
        return normalize_rule({'mode':'token','note':note,'tiers':[{'max_input_tokens':None,'rates':rates(config[kind])}]})
    if kind=='context_tiered_token':
        tiers=config.get(kind)
        if not isinstance(tiers,list) or not tiers:raise ApiOperationsError('AutoDL 阶梯价格缺失',502)
        expected=0; normalized=[]
        for tier in tiers:
            if tier.get('min_context_length')!=expected:raise ApiOperationsError('AutoDL 阶梯区间不连续',502)
            maximum=tier.get('max_context_length')
            if maximum==-1:maximum=None
            normalized.append({'max_input_tokens':maximum,'rates':rates(tier)})
            expected=maximum
        return normalize_rule({'mode':'token','note':note,'tiers':normalized})
    if kind=='json_unit':
        dynamic=config.get('json_unit')
        if isinstance(dynamic,dict) and dynamic.get('price_type')=='simple_token' and dynamic.get('timezone')=='Asia/Shanghai':
            periods=[];default=None
            for tier in dynamic.get('tiers',[]):
                nested={'mode':'token','tiers':[{'max_input_tokens':None,'rates':rates(tier.get('price'))}]}
                windows=tier.get('windows')
                if windows:
                    for window in windows:periods.append({**window,'rule':nested})
                elif default is None:default=nested
                else:raise ApiOperationsError('AutoDL 分时默认价格不唯一',502)
            if default and periods:
                try:return normalize_rule({'mode':'scheduled','timezone':'Asia/Shanghai','periods':periods,'default':default,'note':note})
                except ApiOperationsError:
                    return {'mode':'unpriced','currency':'CNY','note':'分时参数的分钟单位或区间未通过校验，请对照官网说明确认。'}
    # Keep complete raw rules for modes that need a dedicated calculator.
    return {'mode':'unpriced','currency':'CNY','note':'原始报价已导入；分时、多模态或按次规则需要确认。'}


class PriceTables(HTMLParser):
    def __init__(self):
        super().__init__();self.tables=[];self.table=None;self.row=None;self.cell=None;self.parts=[]
    def handle_starttag(self, tag, attrs):
        attrs=dict(attrs)
        if tag=='table':self.table=[]
        elif self.table is not None and tag=='tr':self.row=[]
        elif self.row is not None and tag in {'td','th'}:
            self.cell={'text':'','rowspan':min(int(attrs.get('rowspan','1')),100),'colspan':min(int(attrs.get('colspan','1')),32)};self.parts=[]
        elif self.cell is not None and tag in {'br','p','div'}:self.parts.append('\n')
    def handle_data(self, value):
        if self.cell is not None:self.parts.append(value)
    def handle_endtag(self, tag):
        if tag in {'td','th'} and self.cell is not None:
            self.cell['text']=''.join(self.parts).strip();self.row.append(self.cell);self.cell=None
        elif tag=='tr' and self.row is not None:
            self.table.append(self.row);self.row=None
        elif tag=='table' and self.table is not None:
            self.tables.append(self.table);self.table=None


def expand_table(table):
    pending={};result=[]
    for cells in table:
        row={index:value for index,(value,left) in pending.items()}
        pending={index:(value,left-1) for index,(value,left) in pending.items() if left>1}
        column=0
        for cell in cells:
            while column in row:column+=1
            for _ in range(cell['colspan']):
                row[column]=cell['text']
                if cell['rowspan']>1:pending[column]=(cell['text'],cell['rowspan']-1)
                column+=1
        result.append([row.get(index,'') for index in range(max(row,default=-1)+1)])
    return result


def token_bound(value):
    value=re.sub(r'\s+','',value).replace(',','')
    if value in {'无阶梯计价','不限','-','—'}:return 0,None
    matches=re.findall(r'(\d+(?:\.\d+)?)\s*([KM]?)',value,re.I)
    numbers=[int(Decimal(number)*({'K':1000,'M':1000000}.get(unit.upper(),1))) for number,unit in matches]
    if len(numbers)==2:return numbers[0],numbers[1]
    if len(numbers)==1 and ('≤' in value or '<=' in value):return 0,numbers[0]
    raise ValueError('Unsupported token interval')


def qianwen_rows(document):
    parser=PriceTables()
    try:parser.feed(document)
    except (ValueError,TypeError):raise ApiOperationsError('千问价格表结构变化，已保留原报价',502) from None
    models=defaultdict(list)
    for table in parser.tables:
        rows=expand_table(table)
        if not rows:continue
        headers=rows[0]
        def index(pattern):return next((i for i,v in enumerate(headers) if pattern in v),None)
        model_col,input_col,output_col,interval_col=index('Model ID'),index('输入单价'),index('输出单价'),index('输入Token数')
        if any(i is None for i in (model_col,input_col,output_col)):continue
        if '每百万' not in headers[input_col] or '每百万' not in headers[output_col]:continue
        for row in rows[1:]:
            if max(model_col,input_col,output_col)>=len(row):continue
            match=re.match(r'([A-Za-z][A-Za-z0-9_.-]*)',row[model_col])
            if not match:continue
            name=match.group(1)
            raw={'headers':headers,'cells':row}
            try:
                prices=[]
                for col in (input_col,output_col):
                    m=re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*元\s*',row[col])
                    if not m:raise ValueError('Non-CNY or non-token price')
                    prices.append(m.group(1))
                lower,upper=token_bound(row[interval_col]) if interval_col is not None and interval_col<len(row) else (0,None)
                models[name].append((lower,upper,prices,raw))
            except ValueError:models[name].append((None,None,None,raw))
    result=[]
    for name,entries in models.items():
        tiers=[]; expected=0; invalid=False
        unique={(lower,upper,tuple(prices) if prices else None) for lower,upper,prices,_ in entries}
        for lower,upper,prices in sorted(unique,key=lambda row:(row[0] is None,row[0] or 0,row[1] or 2**53,str(row[2]))):
            if prices is None or lower!=expected or (upper is not None and upper<=lower):invalid=True;break
            tiers.append({'max_input_tokens':upper,'rates':{'input':prices[0],'output':prices[1]}});expected=upper
        rule={'mode':'unpriced','currency':'CNY','note':'存在多种模式、币种或无法自动解释的价格，请核对原始表格。'}
        if not invalid and tiers:
            rule=normalize_rule({'mode':'token','tiers':tiers,'note':'官方公开按量原价；缓存与其他附加计费尚需单独确认。'})
        result.append({'model':name,'rule':rule,'raw':{'tables':[entry[3] for entry in entries]}})
    if not result:raise ApiOperationsError('千问未返回可识别价格表，已保留原报价',502)
    return result


class PriceSources:
    def __init__(self, client=None):
        self.client=client or httpx.AsyncClient(timeout=25,follow_redirects=False,trust_env=False)

    async def read(self, method, url, **kwargs):
        # URLs come exclusively from the verified constants above, never user input.
        try:
            async with self.client.stream(method,url,**kwargs) as response:
                if response.status_code!=200:raise ApiOperationsError('报价源暂不可用，已保留原报价',502)
                data=bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data)>MAX_BYTES:raise ApiOperationsError('报价响应过大，已保留原报价',502)
                return bytes(data)
        except httpx.HTTPError:raise ApiOperationsError('报价同步失败，已保留原报价',502) from None

    async def fetch(self, account, *, allow_empty=False):
        kind=account['kind']
        if kind=='autodl':
            group=account['billing_group']
            if group not in {'discount','enterprise'}:raise ApiOperationsError('请先明确 AutoDL 计费分组：discount 或 enterprise')
            rows=[];total=None
            for page in range(1,51):
                raw=await self.read('POST',AUTODL,json={'token_group':group,'page_size':100,'page_index':page,'model_types':[],'unified_tag_ids':[]})
                try:
                    value=json.loads(raw);data=value['data'];batch=data['list']
                    if value['code']!='Success' or type(data['result_total']) is not int or not isinstance(batch,list):raise ValueError()
                    if total is None:total=data['result_total']
                    if allow_empty and total==0 and not batch and not rows:return [],AUTODL+'#'+group
                    if not 0<total<=5000 or data['result_total']!=total:raise ValueError()
                    for row in batch:
                        if row.get('token_group')!=group:raise ValueError()
                        rows.append({'model':row['model_name'],'raw':row,'rule':autodl_rule(row)})
                    if len(rows)>=total:
                        if len(rows)!=total or len({row['model'] for row in rows})!=total:raise ValueError()
                        return rows,AUTODL+'#'+group
                    if not batch:raise ValueError()
                except (ValueError,KeyError,TypeError):raise ApiOperationsError('AutoDL 报价格式变化，已保留原报价',502) from None
            raise ApiOperationsError('AutoDL 报价分页超限',502)
        if kind=='qianwen':
            raw=await self.read('GET',QIANWEN)
            try:return qianwen_rows(raw.decode('utf-8')),QIANWEN
            except UnicodeDecodeError:raise ApiOperationsError('千问价格页面编码无效',502) from None
        if kind=='qiqi':raise ApiOperationsError('七七报价需要授权读取；请先导入官方导出或手动确认价格',409)
        raise ApiOperationsError('此服务商请导入并确认价格',409)

    async def close(self):
        await self.client.aclose()
