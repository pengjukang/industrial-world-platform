interface Visitor {
  login: string
  role: 'view' | 'operate'
}

/** Who is looking from another machine; the gateway writes it into the page. Null on this machine. */
export const visitor: Visitor | null = JSON.parse(
  document.querySelector<HTMLMetaElement>('meta[name="forgeworld-visitor"]')?.content ?? 'null'
)

/** Viewers get no controls. The gateway also refuses whatever they send, so this is only for show. */
export const canOperate = visitor?.role !== 'view'

/** From another machine everything goes through the gateway that served the page. */
export const serviceUrl = (local: string) => (visitor ? location.origin : local)
