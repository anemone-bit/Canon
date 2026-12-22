/**
 * 新密码的口径。
 *
 * 与后端 identity/users.py 的 password_problem 镜像同一套规则、同一个顺序
 * （长度 → 用户名 → 旧密码）：前端只做「提前拦住明显不对的」，最终说了算的永远在
 * 后端——绕过前端直接打接口的人由后端的 422 挡住。
 */

export const PASSWORD_MIN = 10
export const PASSWORD_MAX = 256

/** 不合规则的原因；合规返回空串。空输入不算错（必填由表单管）。 */
export function passwordProblem(
  newPassword: string,
  { oldPassword, username }: { oldPassword: string; username: string },
): string {
  if (!newPassword) return ''
  if (newPassword.length < PASSWORD_MIN || newPassword.length > PASSWORD_MAX) {
    return `新密码长度要在 ${PASSWORD_MIN}–${PASSWORD_MAX} 个字符之间`
  }
  if (newPassword === username) return '新密码不能和用户名一样'
  if (newPassword === oldPassword) return '新密码不能和旧密码一样'
  return ''
}
