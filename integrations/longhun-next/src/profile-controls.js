import { findBuiltinPersona } from './builtin-personas.js';

export const DEFAULT_TEST_GROUP = '9900009901';
const fail = code => { throw Object.assign(new Error(code), { code }); };
const empty = Object.freeze([]);
export const DEFAULT_ACCESS = Object.freeze({ allowGroups: Object.freeze([DEFAULT_TEST_GROUP]), denyGroups: empty });
export const DEFAULT_ROLES = Object.freeze({ active: null, maxInjectChars: 6000, roles: empty });
export const isGroupId = s => typeof s === 'string' && /^[1-9]\d{4,13}$/.test(s);
const roleName = s => typeof s === 'string' && /^[\p{L}\p{N}_-]{1,32}$/u.test(s);

function fields(value, keys, code) {
  if (!value || typeof value !== 'object' || Array.isArray(value) || Reflect.ownKeys(value).length !== keys.length) fail(code);
  return keys.map(key => {
    const prop = Object.getOwnPropertyDescriptor(value, key);
    if (!prop || !Object.hasOwn(prop, 'value')) fail(code);
    return prop.value;
  });
}

function list(values, limit, code, parse) {
  if (!Array.isArray(values) || values.length > limit || Reflect.ownKeys(values).length !== values.length + 1) fail(code);
  return Object.freeze(Array.from({ length: values.length }, (_, i) => {
    const prop = Object.getOwnPropertyDescriptor(values, String(i));
    if (!prop || !Object.hasOwn(prop, 'value')) fail(code);
    return parse(prop.value);
  }));
}

export function validateAccess(raw) {
  const code = 'ACCESS_INVALID';
  const group = s => { if (!isGroupId(s)) fail(code); return s; };
  const [allow, deny] = fields(raw, ['allowGroups', 'denyGroups'], code);
  const clean = source => Object.freeze([...new Set(list(source, 50, code, group))]);
  return Object.freeze({ allowGroups: clean(allow), denyGroups: clean(deny) });
}

export function canUseGroup(access, groupId) {
  return isGroupId(groupId) && access.allowGroups.includes(groupId) && !access.denyGroups.includes(groupId);
}

export function validateRoles(raw) {
  const code = 'ROLE_INVALID';
  const [active, maxInjectChars, input] = fields(raw, ['active', 'maxInjectChars', 'roles'], code);
  if (!Number.isSafeInteger(maxInjectChars) || maxInjectChars < 1000 || maxInjectChars > 20000) fail(code);
  const names = new Set();
  const roles = list(input, 12, code, item => {
    const [name, content] = fields(item, ['name', 'content'], code);
    if (!roleName(name) || names.has(name.toLowerCase()) || typeof content !== 'string' ||
        !content.trim() || content.length > 20000 || /[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/.test(content)) fail(code);
    names.add(name.toLowerCase());
    return Object.freeze({ name, content: content.replace(/\r\n/g, '\n').trim() });
  });
  if (active !== null && !findBuiltinPersona(active) && !roles.some(role => role.name === active)) fail(code);
  const result = Object.freeze({ active, maxInjectChars, roles });
  if (Buffer.byteLength(JSON.stringify(result, null, 2), 'utf8') > 96000) fail(code);
  return result;
}

export function activeRoleText(profile) {
  const role = profile.roles.find(r => r.name === profile.active);
  const body = findBuiltinPersona(profile.active)?.prompt ?? role?.content;
  if (!body) return '';
  const result = body.slice(0, profile.maxInjectChars);
  return result.replace(/[\uD800-\uDBFF]$/, '');
}
