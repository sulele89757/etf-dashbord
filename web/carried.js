(() => {
const PARTITIONS = [
  'funds', 'csindex.valuation', 'csindex.pe_history', 'csindex.top10',
  'danjuan.current', 'danjuan.pe_history', 'danjuan.pb_history', 'fund_holdings', 'treasury'
];
const USED_FOR = {
  valuation: '估值', name: '基金名称与类型', index: '指数映射', tracked_index: '跟踪指数',
  companies: '成分股', holdings: '重仓披露', treasury: '国债收益率', latest: '最新读数'
};

function carriedKey(item) {
  if (!item || typeof item !== 'object' || !PARTITIONS.includes(item.partition)
      || typeof item.key !== 'string' || !item.key.trim()) return 'source_error';
  if (item.key === '-') return item.partition;
  if (!/^[A-Za-z0-9_][A-Za-z0-9_.-]*$/.test(item.key)) return 'source_error';
  return item.partition + '[' + item.key + ']';
}

const USED_FIELDS = { 'funds[].name': '基金名称', 'funds[].index': '指数映射', 'funds[].index_code': '指数代码', 'funds[].type': '基金类型' };

function carriedUsedFor(item) {
  const fields = Array.isArray(item && item.used_for) ? item.used_for : [];
  return fields.map((text) => {
    const raw = String(text);
    return USED_FIELDS[raw] || USED_FOR[raw] || raw.replace(/^(?:valuation|valuations|csindex|danjuan)\./, '').replace(/^indices\[.*?\]\./, '') || '已展示读数';
  }).filter((v, i, a) => a.indexOf(v) === i);
}

function carriedLine(item) {
  const used = carriedUsedFor(item);
  return carriedKey(item) + ' 沿用自 ' + (item && typeof item.carried_from === 'string' && item.carried_from ? item.carried_from : '未返回原始时点')
    + (used.length ? '（用于 ' + used.join('、') + '）' : '');
}
window.NTDCarried = Object.freeze({ key: carriedKey, line: carriedLine, usedFor: carriedUsedFor });
})();
