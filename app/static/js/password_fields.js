// Shared password reveal and optional confirmation guidance. No credential persistence.
;(() => {
    const toggleSelector = '[data-password-toggle]'
    const inputSelector = '[data-password-input]'

    const controlledInput = (button) => {
        const input = document.getElementById(button.getAttribute('aria-controls') || '')
        return input instanceof HTMLInputElement && input.matches(inputSelector) && input.form === button.form
            ? input
            : null
    }

    const setVisibility = (button, input, visible) => {
        input.type = visible ? 'text' : 'password'
        const label = button.dataset.passwordLabel || 'password'
        button.setAttribute('aria-label', (visible ? 'Hide ' : 'Show ') + label)
        const icon = document.createElement('i')
        icon.dataset.lucide = visible ? 'eye-off' : 'eye'
        icon.setAttribute('data-password-icon', '')
        icon.setAttribute('aria-hidden', 'true')
        icon.className = 'h-4 w-4'
        button.replaceChildren(icon)
        window.lucide?.createIcons()
    }

    const updateConfirmation = (form) => {
        const hint = form.querySelector('[data-password-confirmation-feedback]')
        const password = form.querySelector('[data-password-new]')
        const confirmation = form.querySelector('[data-password-confirm]')
        if (!hint || !(password instanceof HTMLInputElement) || !(confirmation instanceof HTMLInputElement)) return

        const complete = password.value.length > 0 && confirmation.value.length > 0
        const matches = complete && password.value === confirmation.value
        const message = !complete
            ? 'Repeat the new password exactly.'
            : matches
              ? 'Passwords match.'
              : 'Passwords do not match.'
        if (hint.textContent.trim() !== message) hint.textContent = message
        hint.classList.toggle('text-content-muted', !complete)
        hint.classList.toggle('text-status-normal-text', matches)
        hint.classList.toggle('text-status-critical-text', complete && !matches)
    }

    const initialize = () => {
        document.querySelectorAll(toggleSelector).forEach((button) => {
            if (controlledInput(button)) {
                button.classList.remove('hidden')
                button.classList.add('inline-flex')
            }
        })
        document.querySelectorAll('form[data-local-password-action]').forEach(updateConfirmation)
    }

    const maskPasswords = (root) => {
        root.querySelectorAll(toggleSelector).forEach((button) => {
            const input = controlledInput(button)
            if (input && input.type === 'text') setVisibility(button, input, false)
        })
    }

    document.addEventListener('click', (event) => {
        const button = event.target instanceof Element ? event.target.closest(toggleSelector) : null
        if (!(button instanceof HTMLButtonElement)) return
        const input = controlledInput(button)
        if (input && !input.disabled) setVisibility(button, input, input.type === 'password')
    })

    const onInput = (event) => {
        const field = event.target
        if (
            field instanceof HTMLInputElement &&
            field.matches('[data-password-new], [data-password-confirm]') &&
            field.form?.matches('[data-local-password-action]')
        )
            updateConfirmation(field.form)
    }
    document.addEventListener('input', onInput)
    document.addEventListener('change', onInput)
    document.addEventListener(
        'submit',
        (event) => {
            if (event.target instanceof HTMLFormElement) maskPasswords(event.target)
        },
        true
    )
    document.addEventListener('htmx:beforeHistorySave', () => maskPasswords(document))
    document.addEventListener('htmx:afterSwap', initialize)
    window.addEventListener('pageshow', (event) => {
        if (event.persisted) maskPasswords(document)
        initialize()
    })
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initialize)
    } else {
        initialize()
    }
})()
