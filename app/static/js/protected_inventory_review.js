/* Explicit browser actions on the independently authenticated KAORI review surface. */
;(() => {
    'use strict'
    const root = document.querySelector('[data-protected-review]')
    if (!root) return
    const status = document.getElementById('protected-review-status')
    const signIn = document.getElementById('protected-inventory-sign-in')
    const confirm = document.getElementById('protected-inventory-confirm')
    const approve = document.getElementById('protected-inventory-approve')
    const returnLink = document.getElementById('protected-review-return')
    const theme = document.getElementById('protected-review-theme')
    let proof = null
    const say = (message) => { status.textContent = message }
    if (window.matchMedia('(prefers-color-scheme: dark)').matches) {
        document.documentElement.classList.add('dark')
    }
    theme.addEventListener('click', () => document.documentElement.classList.toggle('dark'))
    const post = async (action, body) => {
        const response = await fetch('/inventory-review/' + action, {
            method: 'POST',
            credentials: 'same-origin',
            redirect: 'error',
            cache: 'no-store',
            headers: {
                'Content-Type': 'application/x-www-form-urlencoded',
                'X-CSRF-Token': root.dataset.csrf,
            },
            body,
        })
        if (!response.ok) throw new Error('request denied or unavailable')
        return response.json()
    }
    const bindIdentityForm = (form, action, onSuccess) => {
        if (!form) return
        const submit = form.querySelector('button[type="submit"]')
        form.addEventListener('submit', async (event) => {
            event.preventDefault()
            if (submit.disabled) return
            submit.disabled = true
            const body = new URLSearchParams(new FormData(form))
            form.reset()
            say('Verifying identity…')
            try {
                await onSuccess(await post(action, body))
            } catch {
                say('Identity could not be verified or the review is unavailable.')
                submit.disabled = false
            }
        })
    }
    bindIdentityForm(signIn, 'session', (data) => {
        if (data.authenticated !== true) throw new Error('sign in unavailable')
        window.location.reload()
    })
    bindIdentityForm(confirm, 'confirm-identity', (data) => {
        if (typeof data.proof !== 'string' || !/^[A-Za-z0-9_-]{43}$/.test(data.proof)) {
            throw new Error('invalid proof')
        }
        proof = data.proof
        approve.disabled = false
        approve.focus()
        say('Identity confirmed. Review the snapshot and explicitly approve if correct.')
    })
    if (approve) {
        approve.addEventListener('click', async () => {
            if (approve.disabled || proof === null) return
            approve.disabled = true
            const body = new URLSearchParams({ proof })
            proof = null
            say('Recording review…')
            try {
                const result = await post('approve', body)
                if (result.review !== 'approved' || result.publication_authorized !== false) {
                    throw new Error('unexpected outcome')
                }
                say('Review approved. Inventory has not been published.')
            } catch {
                say('The decision could not be confirmed. Do not retry; return to Inventory and read the committed status.')
            }
            if (confirm) {
                confirm.hidden = true
                confirm.classList.add('hidden')
            }
            returnLink.hidden = false
            returnLink.classList.remove('hidden')
            returnLink.focus()
        })
    }
})()
