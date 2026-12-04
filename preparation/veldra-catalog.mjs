const validId = id => typeof id === 'string' && /^[1-9][0-9]*$/.test(id) && Number.isSafeInteger(Number(id));
const validName = name => typeof name === 'string' && name.trim() && name.length <= 140;
const unique = (items, key) => new Set(items.map(item => item[key])).size === items.length;

export function validateCatalog(categories) {
  if (!Array.isArray(categories) || !categories.length || categories.length > 200 ||
      categories.some(item => !item || !validId(item.id) || !validName(item.name)) || !unique(categories, 'id')) {
    throw Error('La liste de catégories Veldra est invalide.');
  }
  return categories.map(({ id, name, groups = [] }) => {
    if (!Array.isArray(groups) || groups.length > 40 || groups.some(group => !group ||
      typeof group.slug !== 'string' || !/^[a-z0-9_-]{1,64}$/i.test(group.slug) || !validName(group.name) ||
      typeof group.required !== 'boolean' || typeof group.multiple !== 'boolean' ||
      !Array.isArray(group.options) || !group.options.length || group.options.length > 200 ||
      group.options.some(option => !option || !validId(option.id) || !validName(option.name)) ||
      !unique(group.options, 'id')) || !unique(groups, 'slug')) {
      throw Error('Les détails de la catégorie « ' + name + ' » sont invalides.');
    }
    return { id, name, groups: groups.map(group => ({
      slug: group.slug, name: group.name, required: group.required, multiple: group.multiple,
      options: group.options.map(({ id, name }) => ({ id, name }))
    })) };
  });
}
