export const fieldLabels = {
  '/industry': '产业名称',
  '/region': '研究地区',
  '/period/from': '起始年份',
  '/period/to': '结束年份',
  '/focus': '关注重点',
  '/knowledge_base_id': '资料库标识',
  '/style': '写作风格',
  '/length': '报告篇幅',
  '/as_of': '证据截至日期',
  '/companies': '对标企业',
  '/indicator': '景气指标',
  '/granularity': '统计频率',
  '/target_segment': '招商细分赛道',
  '/origin': '出发地区',
  '/target_market': '目标市场',
  '/product': '出海产品',
}

export const optionLabels = {
  official: '正式', quarter: '季度', standard: '标准版', brief: '精简版',
}
const fieldOrder = [
  '/industry', '/region', '/period/from', '/period/to', '/companies', '/indicator', '/granularity',
  '/target_segment', '/origin', '/target_market', '/product', '/as_of', '/focus',
  '/length', '/knowledge_base_id', '/style',
]
const hidden = new Set(['/template_id', '/report_type'])

function resolve(root, schema) {
  if (schema.$ref?.startsWith('#/$defs/')) {
    return resolve(root, root.$defs[schema.$ref.slice(8)])
  }
  if (schema.anyOf) {
    const nonNull = schema.anyOf.find((item) => item.type !== 'null')
    return { ...schema, ...nonNull, nullable: schema.anyOf.some((item) => item.type === 'null') }
  }
  return schema
}

export function schemaFields(schema) {
  function fields(object, parents = []) {
    return Object.entries(object.properties || {}).flatMap(([key, definition]) => {
      const path = [...parents, key]
      const pointer = '/' + path.join('/')
      const resolved = resolve(schema, definition)
      if (hidden.has(pointer)) return []
      if (resolved.type === 'object') return fields(resolved, path)
      return [{
        ...resolved, path, pointer, required: object.required?.includes(key) ?? false,
        label: fieldLabels[pointer] || resolved.title || key,
      }]
    })
  }
  const rank = (field) => {
    const index = fieldOrder.indexOf(field.pointer)
    return index < 0 ? fieldOrder.length : index
  }
  return fields(schema).sort((a, b) => rank(a) - rank(b))
}

export function initialValues(fields) {
  return Object.fromEntries(fields.map((field) => [
    field.pointer,
    field.const ?? field.default ?? '',
  ]))
}

export function prepareSpec(template, fields, values) {
  const spec = { template_id: template.template_id, report_type: template.report_type }
  const errors = {}
  for (const field of fields) {
    const { pointer, path } = field
    let value = String(values[pointer] ?? '').trim()
    if (field.const !== undefined) value = field.const
    if (field.type === 'array') {
      value = value.split(/\r?\n/).map((line) => line.trim()).filter(Boolean)
      if (value.length < (field.minItems ?? 0)) errors[pointer] = '至少填写 ' + field.minItems + ' 项，每行一项。'
      if (field.uniqueItems && new Set(value).size !== value.length) errors[pointer] = '请删除重复项。'
    } else if (value === '') {
      if (field.required) errors[pointer] = '请填写' + field.label + '。'
      if (!field.nullable) continue
      value = null
    } else if (field.pattern && !new RegExp(field.pattern).test(value)) {
      errors[pointer] = pointer.startsWith('/period/') ? '请输入 4 位年份。' : '输入格式有误。'
    } else if (field.enum && !field.enum.includes(value)) {
      errors[pointer] = '请选择可用选项。'
    }
    let target = spec
    for (const segment of path.slice(0, -1)) target = (target[segment] ??= {})
    target[path.at(-1)] = value
  }
  if (!errors['/period/from'] && !errors['/period/to'] && spec.period?.from > spec.period?.to) {
    errors['/period/to'] = '结束年份应等于或晚于起始年份。'
  }
  if (spec.report_type === 'overseas_assessment' && spec.target_market) spec.region = spec.target_market
  return { spec, errors }
}

export function validationMessages(details) {
  return Array.isArray(details?.errors) ? details.errors.map(({ path, message }) => {
    const parent = path?.replace(/\/\d+$/, '')
    const field = fieldLabels[parent] || ({ '/period': '研究期间' }[parent]) || path
    return field ? field + ' · ' + message : message
  }) : []
}

export function latestTemplates(templates) {
  const latest = new Map()
  for (const item of templates) {
    const key = JSON.stringify([item.report_type, item.template_id])
    if (!latest.has(key) || item.version > latest.get(key).version) latest.set(key, item)
  }
  return [...latest.values()]
}
