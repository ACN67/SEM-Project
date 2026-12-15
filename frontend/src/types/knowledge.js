export const sourceTypes = { government: '官方', association: '协会', filing: '年报', research: '研究' }

function splitTags(text = '') {
  return [...new Set(text.split(/[,，]/).map(tag => tag.trim()).filter(Boolean))]
}

export function labelsFrom(fields, prefix = '') {
  return {
    [prefix + 'industries']: splitTags(fields.industries),
    [prefix + 'regions']: splitTags(fields.regions),
  }
}

export function tagFields(row = {}, prefix = '') {
  return {
    industries: (row[prefix + 'industries'] || []).join('，'),
    regions: (row[prefix + 'regions'] || []).join('，'),
  }
}

export function metadataFrom({ title, publisher, published_at }) {
  return Object.fromEntries(Object.entries({ title, publisher, published_at }).filter(([, value]) => value))
}
