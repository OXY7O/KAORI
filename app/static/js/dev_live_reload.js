;(() => {
    const script = document.currentScript
    const endpoint = script?.dataset.kaoriDevUrl
    const initialRevision = script?.dataset.kaoriDevRevision
    if (
        !endpoint ||
        !initialRevision ||
        location.protocol !== 'https:' ||
        !['localhost', '127.0.0.1'].includes(location.hostname)
    )
        return

    let dirty = false
    for (const eventName of ['input', 'change']) {
        document.addEventListener(
            eventName,
            (event) => {
                if (event.target instanceof Element && event.target.closest('form, [contenteditable=true]')) {
                    dirty = true
                }
            },
            true
        )
    }

    const scroller = document.querySelector('[data-kaori-main-scroll]')
    const scrollKey = 'kaori:dev-reload:scroll:' + location.pathname + location.search
    try {
        const previous = sessionStorage.getItem(scrollKey)
        if (previous !== null) {
            sessionStorage.removeItem(scrollKey)
            requestAnimationFrame(() => {
                if (scroller) scroller.scrollTop = Number(previous) || 0
            })
        }
    } catch {
        // Reload still works if the browser disallows session storage.
    }

    const busy = () =>
        dirty ||
        document.hidden ||
        Boolean(document.querySelector('.htmx-request')) ||
        Array.from(document.querySelectorAll('dialog[open], [aria-modal=true]')).some(
            (modal) => modal.getClientRects().length > 0
        ) ||
        Boolean(document.activeElement?.matches('input, select, textarea, [contenteditable=true]'))

    async function check() {
        try {
            if (busy()) return
            const response = await fetch(endpoint, { credentials: 'omit', cache: 'no-store', redirect: 'error' })
            const revision = response.headers.get('X-Kaori-Dev-Revision')
            if (response.status === 204 && revision && revision !== initialRevision && !busy()) {
                try {
                    if (scroller) sessionStorage.setItem(scrollKey, String(scroller.scrollTop))
                } catch {}
                location.replace(location.href)
            }
        } catch {
            // The local server may be between reloader processes; retry normally.
        } finally {
            setTimeout(check, 3500)
        }
    }
    setTimeout(check, 3500)
})()
