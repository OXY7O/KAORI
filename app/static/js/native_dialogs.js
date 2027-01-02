;(() => {
    const openSelector = '[data-kaori-dialog-open]'
    const closeSelector = '[data-kaori-dialog-close]'
    const dialogSelector =
        'dialog[data-kaori-native-dialog], dialog[data-kaori-runtime-observation-dialog], dialog[data-kaori-binding-dialog]'

    const resolveDialog = (control) => {
        if (!(control instanceof HTMLElement)) return null
        const targetId = control.dataset.dialogTarget
        if (!targetId) return null
        const dialog = document.getElementById(targetId)
        return dialog instanceof HTMLDialogElement ? dialog : null
    }

    // Optional client-side affordance only; the server still verifies the exact name.
    const syncExactConfirmation = (container) => {
        if (!(container instanceof HTMLElement)) return
        const input = container.querySelector('[data-kaori-exact-confirmation]')
        const submit = container.querySelector('[data-kaori-exact-confirm-submit]')
        if (!(input instanceof HTMLInputElement) || !(submit instanceof HTMLButtonElement)) return
        submit.disabled = input.value !== input.dataset.kaoriExactConfirmation
    }

    document.addEventListener('input', (event) => {
        const input = event.target
        if (!(input instanceof HTMLInputElement) || !input.matches('[data-kaori-exact-confirmation]')) return
        syncExactConfirmation(input.closest('[data-kaori-host-retirement-confirmation]'))
    })

    const showDialog = (dialog) => {
        if (!(dialog instanceof HTMLDialogElement) || dialog.open) return
        syncExactConfirmation(dialog.querySelector('[data-kaori-host-retirement-confirmation]'))
        try {
            if (typeof dialog.showModal === 'function') dialog.showModal()
            else dialog.setAttribute('open', '')
        } catch {
            dialog.setAttribute('open', '')
        }
        requestAnimationFrame(() => {
            const autofocus = dialog.querySelector('[autofocus]')
            const focusable = dialog.querySelector(
                'button:not([disabled]), a[href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
            )
            ;(autofocus || focusable)?.focus?.({ preventScroll: true })
            window.renderKaoriIcons?.()
        })
    }

    // Local, bounded page window for already-authorized grant metadata.
    document.addEventListener('click', (event) => {
        const button = event.target.closest?.('[data-kaori-grant-history-direction], [data-kaori-grant-history-index]')
        const dialog = button?.closest('dialog[data-kaori-grant-history]')
        if (!dialog || button.disabled) return
        const pages = [...dialog.querySelectorAll('[data-kaori-grant-history-page]')]
        const current = pages.findIndex((page) => !page.hidden)
        const next = button.hasAttribute('data-kaori-grant-history-index')
            ? Number(button.dataset.kaoriGrantHistoryIndex)
            : current + (button.dataset.kaoriGrantHistoryDirection === 'next' ? 1 : -1)
        if (!Number.isInteger(next) || next < 0 || next >= pages.length) return
        pages.forEach((page, index) => {
            page.hidden = index !== next
        })
        const summary = dialog.querySelector('[data-kaori-grant-history-count]')
        const total = Number(summary.dataset.totalRecords)
        summary.textContent = `Showing ${next * 5 + 1}–${Math.min((next + 1) * 5, total)} of ${total} Records`
        const prev = dialog.querySelector('[data-kaori-grant-history-direction="previous"]')
        const forward = dialog.querySelector('[data-kaori-grant-history-direction="next"]')
        prev.disabled = next === 0
        forward.disabled = next === pages.length - 1
        const navigation = dialog.querySelector('[data-kaori-grant-history-navigation]')
        const numbers = [...navigation.querySelectorAll('[data-kaori-grant-history-index]')]
        let visible = numbers
            .map((_, index) => index)
            .filter(
                (index) =>
                    pages.length <= 5 ||
                    index === 0 ||
                    index === pages.length - 1 ||
                    Math.abs(index - next) <= 1 ||
                    (next === 0 && index === 2) ||
                    (next === pages.length - 1 && index === pages.length - 3)
            )
        numbers.forEach((number, index) => {
            number.hidden = !visible.includes(index)
            number.className = index === next ? navigation.dataset.currentClass : navigation.dataset.defaultClass
            if (index === next) number.setAttribute('aria-current', 'page')
            else number.removeAttribute('aria-current')
        })
        navigation.querySelectorAll('[data-kaori-grant-history-ellipsis]').forEach((marker) => {
            const index = Number(marker.dataset.kaoriGrantHistoryEllipsis)
            const offset = visible.indexOf(index)
            marker.hidden = offset < 0 || offset === visible.length - 1 || visible[offset + 1] === index + 1
        })
        if (button.disabled || button.hidden) numbers[next]?.focus({ preventScroll: true })
    })

    const openDialog = (control) => showDialog(resolveDialog(control))

    // Workspace HTMX writes refresh committed evidence and append an OOB toast.
    // Only dialogs that opt into persistence are reopened after their owning
    // workspace is swapped; an explicit Close, Escape, or non-HTMX navigation
    // still dismisses them normally.
    let pendingDialogId = null
    document.addEventListener('htmx:beforeSwap', (event) => {
        const workspace = event.detail?.target || event.target
        if (!(workspace instanceof HTMLElement) || workspace.id !== 'tenant-admin-workspace') return
        const opened = workspace.querySelector(
            'dialog[data-kaori-native-dialog][data-kaori-dialog-preserve-on-swap][open]'
        )
        pendingDialogId = opened?.id || null
    })

    document.addEventListener('htmx:afterSwap', (event) => {
        const workspace = event.detail?.target || event.target
        if (!(workspace instanceof HTMLElement) || workspace.id !== 'tenant-admin-workspace') return
        const targetId = pendingDialogId
        pendingDialogId = null
        if (!targetId) return
        const nextDialog = document.getElementById(targetId)
        if (nextDialog instanceof HTMLDialogElement && nextDialog.matches('[data-kaori-dialog-preserve-on-swap]'))
            showDialog(nextDialog)
    })

    document.addEventListener('htmx:responseError', () => {
        pendingDialogId = null
    })

    // A native dialog covers page toasts. Keep failed issuer submissions visible in that dialog.
    const issuerReviewForm = (event) => {
        const initiator = event.detail?.elt || event.target
        if (!(initiator instanceof HTMLElement)) return null
        return initiator.closest('form[data-kaori-issuer-review-form]')
    }
    const issuerReviewSection = (event) => issuerReviewForm(event)?.closest('#automation-issuer-setup-review')
    document.addEventListener('htmx:beforeRequest', (event) => {
        const section = issuerReviewSection(event)
        const alert = section?.querySelector('[data-kaori-issuer-review-error]')
        const panel = section?.querySelector('[data-kaori-issuer-review-error-panel]')
        const confirmation = section?.querySelector('[data-kaori-issuer-confirmation]')
        if (alert instanceof HTMLElement) alert.textContent = ''
        if (panel instanceof HTMLElement) panel.hidden = true
        if (confirmation instanceof HTMLElement) confirmation.hidden = true
    })
    for (const type of ['htmx:responseError', 'htmx:sendError', 'htmx:timeout']) {
        document.addEventListener(type, (event) => {
            const section = issuerReviewSection(event)
            const alert = section?.querySelector('[data-kaori-issuer-review-error]')
            const panel = section?.querySelector('[data-kaori-issuer-review-error-panel]')
            if (!(alert instanceof HTMLElement) || !(panel instanceof HTMLElement)) return
            const status = event.detail?.xhr?.status
            const needsRecentSignIn =
                event.detail?.xhr?.getResponseHeader?.('X-Kaori-Issuer-Review') === 'recent-sign-in-required'
            const confirmation = section.querySelector('[data-kaori-issuer-confirmation]')
            const confirmAction = confirmation?.querySelector('a')
            if (
                status === 403 &&
                needsRecentSignIn &&
                confirmation instanceof HTMLElement &&
                confirmAction instanceof HTMLAnchorElement
            ) {
                panel.hidden = true
                confirmation.hidden = false
                confirmAction.focus()
                return
            }
            if (confirmation instanceof HTMLElement) confirmation.hidden = true
            alert.textContent =
                status === 403
                    ? 'This account cannot complete the action. Check that you are using the assigned account.'
                    : status === 400 || status === 409
                      ? 'Reload the workspace to check the current setup before trying again.'
                      : 'KAORI could not confirm this submission. Reload the workspace and check the status.'
            panel.hidden = false
        })
    }

    // An Inbox link leads to the same authorized Registry GET with a selected
    // Tenant. Never auto-open an arbitrary ID: the server emits this marker
    // only when the Tenant is present on the authorized registry page.
    const openSelectedDialog = (root = document) => {
        const dialog = root.querySelector?.('dialog[data-kaori-native-dialog][data-kaori-dialog-auto-open]')
        if (dialog instanceof HTMLDialogElement) {
            showDialog(dialog)
            return
        }
        // The Inbox deep link may open only the server-rendered issuer dialog
        // for this authorized workspace, never an arbitrary fragment target.
        if (
            window.location.hash === '#automation-issuer-setup-entry' &&
            root.querySelector?.('#automation-issuer-setup-entry')
        ) {
            const issuerDialog = root.querySelector?.('dialog#automation-issuer-setup-guide[data-kaori-native-dialog]')
            if (issuerDialog instanceof HTMLDialogElement) showDialog(issuerDialog)
        }
        if (window.location.hash === '#kubespray-plan-review' && root.querySelector?.('#kubespray-plan-review')) {
            const planDialog = root.querySelector?.('dialog#automation-evidence-plan[data-kaori-native-dialog]')
            if (planDialog instanceof HTMLDialogElement) {
                const launcher = root.querySelector?.(
                    '#kubespray-plan-review [data-dialog-target="automation-evidence-plan"]'
                )
                launcher?.focus?.({ preventScroll: true })
                showDialog(planDialog)
            }
        }
    }
    window.addEventListener('hashchange', () => openSelectedDialog())
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', () => openSelectedDialog(), { once: true })
    } else {
        openSelectedDialog()
    }
    document.addEventListener('htmx:afterSwap', (event) => {
        const target = event.detail?.target || event.target
        if (!(target instanceof HTMLElement)) return
        if (
            target.id === 'tenant-admin-workspace' ||
            target.id === 'notification-channels-workspace' ||
            target.id === 'infrastructure-automation-results'
        ) {
            // outerHTML swaps can expose the detached old target in the event.
            // Resolve the committed replacement before opening an authorized dialog.
            openSelectedDialog(document.getElementById(target.id) || target)
        }
    })

    // Render the same server-owned state templates as the normal modal.
    // Never retry a write automatically or reveal an HTTP error body.
    const renderSshReferenceState = (slot, state) => {
        const template = slot.closest('dialog')?.querySelector('[data-kaori-ssh-reference-state="' + state + '"]')
        if (!(template instanceof HTMLTemplateElement)) return
        slot.replaceChildren(template.content.cloneNode(true))
        window.renderKaoriIcons?.()
    }
    document.addEventListener('htmx:beforeRequest', (event) => {
        const slot = event.detail?.target
        const source = event.detail?.elt
        if (slot?.id !== 'automation-ssh-reference-slot' || !source?.matches('[data-kaori-dialog-open]')) return
        renderSshReferenceState(slot, 'loading')
    })
    for (const type of ['htmx:responseError', 'htmx:sendError', 'htmx:timeout']) {
        document.addEventListener(type, (event) => {
            const slot = event.detail?.target
            if (slot?.id !== 'automation-ssh-reference-slot') return
            const status = event.detail?.xhr?.status
            renderSshReferenceState(slot, status === 401 || status === 403 ? 'access' : 'error')
        })
    }

    // Opt-in modal keyboard cycle. Native top-layer inertness stays intact;
    // avoid the browser-chrome focus hop between the last and first controls.
    document.addEventListener('keydown', (event) => {
        if (event.key !== 'Tab' || !(event.target instanceof HTMLElement)) return
        const dialog = event.target.closest('dialog[open][data-kaori-dialog-focus-cycle]')
        if (!(dialog instanceof HTMLDialogElement)) return
        const controls = Array.from(
            dialog.querySelectorAll('a[href], button, input, select, textarea, [tabindex]')
        ).filter(
            (control) =>
                control instanceof HTMLElement &&
                control.tabIndex >= 0 &&
                !control.matches(':disabled') &&
                control.getClientRects().length > 0 &&
                getComputedStyle(control).visibility === 'visible' &&
                !control.closest('[inert]')
        )
        if (!controls.length) return
        const first = controls[0],
            last = controls[controls.length - 1]
        if (event.shiftKey ? event.target === first : event.target === last) {
            event.preventDefault()
            ;(event.shiftKey ? last : first).focus()
        }
    })

    // Keep request progress and feedback within the active review surface.
    // A single request owns this slot; never repeat an uncertain decision.
    const reviewModalRequests = new WeakMap()
    const reviewModalConfig = {
        'automation-combined-review-slot': { prefix: 'kaori-combined-review', header: 'X-Kaori-Combined-Review' },
        'automation-runtime-preparation-slot': {
            prefix: 'kaori-runtime-preparation',
            header: 'X-Kaori-Runtime-Review',
        },
    }
    const reviewConfig = (slot) => (Object.hasOwn(reviewModalConfig, slot?.id) ? reviewModalConfig[slot.id] : null)
    const reviewSurface = (slot) => slot.closest('[data-kaori-protected-review-surface],dialog')
    const renderProtectedReviewState = (slot, state) => {
        const config = reviewConfig(slot)
        const template = reviewSurface(slot)?.querySelector('[data-' + config.prefix + '-state="' + state + '"]')
        if (!(template instanceof HTMLTemplateElement)) return
        slot.replaceChildren(template.content.cloneNode(true))
        window.htmx?.process(slot)
        window.renderKaoriIcons?.()
    }
    const protectedReviewSlot = (event) => {
        const slot = event.detail?.target
        return reviewConfig(slot) ? slot : null
    }
    const finishProtectedReview = (slot, request) => {
        const current = reviewModalRequests.get(slot)
        if (!current || current.request !== request) return false
        reviewModalRequests.delete(slot)
        slot.removeAttribute('aria-busy')
        slot.inert = false
        for (const button of current.buttons) {
            if (button.isConnected) button.disabled = false
        }
        if (current.progress) current.progress.hidden = true
        return true
    }
    document.addEventListener('htmx:beforeRequest', (event) => {
        const slot = protectedReviewSlot(event)
        const request = event.detail?.xhr
        if (!slot || !request) return
        if (reviewModalRequests.has(slot)) {
            event.preventDefault()
            return
        }
        const initiator = event.detail?.elt
        if (initiator?.matches('[data-kaori-dialog-open]')) renderProtectedReviewState(slot, 'loading')
        const config = reviewConfig(slot)
        const progress = reviewSurface(slot)?.querySelector('[data-' + config.prefix + '-progress]')
        const label = progress?.querySelector('[data-' + config.prefix + '-progress-label]')
        if (label)
            label.textContent = initiator?.matches('form[hx-post],form[method="post"]')
                ? 'Recording review decision…'
                : 'Checking current review…'
        const buttons = [...slot.querySelectorAll('button:not([disabled])')]
        reviewModalRequests.set(slot, { request, buttons, progress })
        for (const button of buttons) button.disabled = true
        slot.setAttribute('aria-busy', 'true')
        slot.inert = true
        if (progress) progress.hidden = false
    })
    for (const type of ['htmx:responseError', 'htmx:sendError', 'htmx:timeout', 'htmx:sendAbort']) {
        document.addEventListener(type, (event) => {
            const slot = protectedReviewSlot(event)
            if (!slot || !finishProtectedReview(slot, event.detail?.xhr)) return
            const reason = event.detail?.xhr?.getResponseHeader?.(reviewConfig(slot).header)
            const status = event.detail?.xhr?.status
            renderProtectedReviewState(
                slot,
                status === 403 && reason === 'recent-sign-in-required'
                    ? 'identity-required'
                    : status === 409 && reason === 'review-changed'
                      ? 'review-changed'
                      : 'error'
            )
        })
    }
    document.addEventListener('htmx:afterSwap', (event) => {
        const slot = protectedReviewSlot(event)
        if (!slot || !finishProtectedReview(slot, event.detail?.xhr)) return
        if (!slot.querySelector('[data-' + reviewConfig(slot).prefix + '-content]'))
            renderProtectedReviewState(slot, 'error')
    })
    document.addEventListener('htmx:afterRequest', (event) => {
        const slot = protectedReviewSlot(event)
        if (!slot || event.detail?.failed) return
        // A successful transport without the expected committed fragment is
        // not a verified review decision; do not leave the old action enabled.
        if (finishProtectedReview(slot, event.detail?.xhr)) renderProtectedReviewState(slot, 'error')
    })

    // Managed SSH preparation remains a bounded modal; failed POSTs are never replayed.
    // Only the explicitly rendered GET status link may refresh, while open and preparing.
    let managedSSHRefreshTimer = null
    const stopManagedSSHRefresh = () => {
        if (managedSSHRefreshTimer !== null) window.clearTimeout(managedSSHRefreshTimer)
        managedSSHRefreshTimer = null
    }
    const scheduleManagedSSHRefresh = (slot) => {
        stopManagedSSHRefresh()
        const dialog = slot.closest('dialog')
        const link = slot.querySelector('a[data-kaori-managed-ssh-refresh]')
        if (!dialog?.open || !(link instanceof HTMLAnchorElement)) return
        managedSSHRefreshTimer = window.setTimeout(() => {
            managedSSHRefreshTimer = null
            if (dialog.open && link.isConnected && slot.contains(link)) link.click()
        }, 5000)
    }
    document.addEventListener(
        'close',
        (event) => {
            if (event.target?.id === 'automation-managed-ssh-evidence-dialog') stopManagedSSHRefresh()
        },
        true
    )
    const renderManagedSSHEvidenceState = (slot, state) => {
        const template = slot
            .closest('dialog')
            ?.querySelector('[data-kaori-managed-ssh-evidence-state="' + state + '"]')
        if (!(template instanceof HTMLTemplateElement)) return
        stopManagedSSHRefresh()
        slot.replaceChildren(template.content.cloneNode(true))
        window.renderKaoriIcons?.()
    }
    document.addEventListener('htmx:beforeRequest', (event) => {
        const slot = event.detail?.target
        if (slot?.id === 'automation-managed-ssh-evidence-slot') {
            stopManagedSSHRefresh()
            if (event.detail?.elt?.matches('[data-kaori-dialog-open]')) renderManagedSSHEvidenceState(slot, 'loading')
        }
    })
    for (const type of ['htmx:responseError', 'htmx:sendError', 'htmx:timeout']) {
        document.addEventListener(type, (event) => {
            const slot = event.detail?.target
            if (slot?.id === 'automation-managed-ssh-evidence-slot') renderManagedSSHEvidenceState(slot, 'error')
        })
    }
    document.addEventListener('htmx:afterSwap', (event) => {
        const slot = event.detail?.target
        if (slot?.id === 'automation-managed-ssh-evidence-slot') {
            if (!slot.querySelector('[data-kaori-managed-ssh-evidence-content]'))
                renderManagedSSHEvidenceState(slot, 'error')
            else scheduleManagedSSHRefresh(slot)
        }
    })

    document.addEventListener('click', (event) => {
        const button =
            event.target instanceof Element ? event.target.closest('[data-kaori-ssh-public-file-browse]') : null
        button?.form?.querySelector('[data-kaori-ssh-public-file]')?.click()
    })

    // Keep the existing exact POST contract: only the explicitly selected
    // reference's scope, identity and version are submitted.
    document.addEventListener('change', (event) => {
        const select = event.target
        if (!(select instanceof HTMLSelectElement) || !select.matches('[data-kaori-ssh-reference-choice]')) return
        const form = select.form
        const option = select.selectedOptions[0]
        const fields = {
            scope_ref: option?.dataset.scopeRef || '',
            secret_identity_id: option?.dataset.secretIdentityId || '',
            secret_version: option?.dataset.secretVersion || '',
        }
        for (const [name, value] of Object.entries(fields)) {
            const input = form?.elements.namedItem(name)
            if (input instanceof HTMLInputElement) input.value = value
        }
        const submit = form?.querySelector('[data-kaori-ssh-reference-submit]')
        if (submit instanceof HTMLButtonElement) submit.disabled = !Object.values(fields).every(Boolean)
    })

    document.addEventListener('change', async (event) => {
        const input = event.target
        if (!(input instanceof HTMLInputElement) || !input.matches('[data-kaori-ssh-public-file]')) return
        const form = input.form
        const field = form?.elements.namedItem('public_key')
        const status = form?.querySelector('[data-kaori-ssh-public-file-status]')
        const submit = form?.querySelector('[data-kaori-ssh-public-file-submit]')
        if (!(field instanceof HTMLInputElement) || !status || !(submit instanceof HTMLButtonElement)) return
        submit.disabled = true
        const file = input.files?.[0]
        field.value = ''
        status.textContent = ''
        if (!file) return
        if (file.size > 512 || !file.name.endsWith('.pub')) {
            status.textContent = 'Choose an Ed25519 public .pub file, not the private key.'
            return
        }
        try {
            const key = (await file.text()).trim()
            if (!form.isConnected || input.files?.[0] !== file) return
            if (!/^ssh-ed25519 [A-Za-z0-9+/]+={0,2}(?: [^\r\n]*)?$/.test(key)) {
                status.textContent = 'This is not an OpenSSH Ed25519 public key. No file was sent.'
                return
            }
            field.value = key
            submit.disabled = false
            status.textContent = 'Selected: ' + file.name
        } catch {
            if (input.files?.[0] === file) status.textContent = 'Could not read that public key file.'
        }
    })

    const closeDialog = (control) => {
        if (!(control instanceof HTMLElement)) return
        const dialog = control.closest('dialog')
        if (dialog instanceof HTMLDialogElement && dialog.open) dialog.close()
    }

    // Backend selection swaps only dialog content, not the open native dialog.
    document.addEventListener('htmx:afterSwap', (event) => {
        const target = event.detail?.target || event.target
        if (!(target instanceof HTMLElement) || !target.matches('[data-storage-configuration-content]')) return
        const content = document.getElementById(target.id)
        const dialog = content?.closest('dialog[data-storage-configuration-dialog]')
        if (!(dialog instanceof HTMLDialogElement) || !dialog.open) return
        content
            .querySelector('[data-storage-configuration-choice][aria-current="true"]')
            ?.focus?.({ preventScroll: true })
        window.renderKaoriIcons?.()
    })

    const syncHistoricalHandling = (form) => {
        const ack = form.querySelector('input[name="historical_ack"]')
        if (!(ack instanceof HTMLInputElement)) return
        const disconnect = form.querySelector('input[name="historical_handling"]:checked')?.value === 'disconnect'
        const fields = form.querySelector('[data-report-historical-reader-fields]')
        if (fields instanceof HTMLElement) {
            fields.hidden = disconnect
            fields.querySelectorAll('input[type="password"]').forEach((field) => {
                field.disabled = disconnect
                if (disconnect) field.value = ''
            })
        }
        const acknowledgement = form.querySelector('[data-report-historical-acknowledgement]')
        if (acknowledgement instanceof HTMLElement) acknowledgement.hidden = !disconnect
        ack.disabled = !disconnect
        ack.required = disconnect
        if (!disconnect) ack.checked = false
        for (const control of form.elements) {
            if (control instanceof HTMLButtonElement && control.type === 'submit') {
                control.disabled = disconnect && !ack.checked
            }
        }
    }

    const syncStorageTrust = (form) => {
        const panel = form.querySelector('[data-storage-custom-ca]')
        const file = form.querySelector('input[name="ca_file"]')
        if (!(panel instanceof HTMLElement) || !(file instanceof HTMLInputElement)) return
        const custom = form.querySelector('input[name="trust_mode"]:checked')?.value === 'custom'
        panel.hidden = !custom
        file.disabled = !custom
        if (!custom) file.value = ''
    }

    document.addEventListener('change', (event) => {
        const input = event.target
        if (
            input instanceof HTMLInputElement &&
            input.name === 'trust_mode' &&
            input.form &&
            !input.form.classList.contains('htmx-request')
        )
            syncStorageTrust(input.form)
    })

    document.addEventListener('change', (event) => {
        const input = event.target
        if (!(input instanceof HTMLInputElement) || !['historical_handling', 'historical_ack'].includes(input.name))
            return
        if (input.form && !input.form.classList.contains('htmx-request')) syncHistoricalHandling(input.form)
    })

    // Native form validation also applies to keyboard submission. The server
    // independently rejects any direct POST without explicit acknowledgement.
    document.addEventListener(
        'submit',
        (event) => {
            const form = event.target
            if (!(form instanceof HTMLFormElement)) return
            const ack = form.querySelector('input[name="historical_ack"]')
            if (
                ack instanceof HTMLInputElement &&
                form.querySelector('input[name="historical_handling"]:checked')?.value === 'disconnect' &&
                !ack.checked
            ) {
                event.preventDefault()
                event.stopImmediatePropagation()
                syncHistoricalHandling(form)
                ack.reportValidity()
            }
        },
        true
    )

    // A rejected S3 submission swaps feedback only. The browser retains
    // non-secret form values; never round-trip credentials through HTML.
    document.addEventListener('htmx:confirm', (event) => {
        const choice = event.detail?.elt
        if (!(choice instanceof HTMLElement) || !choice.matches('[data-storage-configuration-choice]')) return
        if (choice.closest('dialog')?.querySelector('[data-report-s3-configuration-submit].htmx-request')) {
            event.preventDefault()
        }
    })
    document.addEventListener('htmx:afterRequest', (event) => {
        const form = event.detail?.elt
        if (!(form instanceof HTMLFormElement) || !form.matches('[data-report-s3-configuration-submit]')) return
        form.querySelectorAll('input[type="password"]').forEach((input) => {
            input.value = ''
        })
        syncHistoricalHandling(form)
        syncStorageTrust(form)
        window.renderKaoriIcons?.()
    })

    // Opt-in for credential forms: discard unsaved inputs on Close or Escape.
    document.addEventListener(
        'close',
        (event) => {
            const dialog = event.target
            if (!(dialog instanceof HTMLDialogElement) || !dialog.matches('[data-kaori-dialog-reset-forms]')) return
            if (dialog.matches('[data-storage-configuration-dialog]')) {
                dialog.querySelectorAll('[data-storage-configuration-choice][hx-get]').forEach((choice) => {
                    window.htmx?.trigger(choice, 'htmx:abort')
                })
            }
            if (dialog.matches('[data-storage-configuration-clean-url]')) {
                const url = new URL(window.location.href)
                const poll = dialog.querySelector('[data-report-storage-configuration-poll]')
                for (const name of [
                    'open_configuration',
                    'configure_backend',
                    'configuration_job',
                    'configuration_failed',
                ]) {
                    url.searchParams.delete(name)
                }
                dialog.removeAttribute('data-kaori-dialog-auto-open')
                window.history.replaceState(window.history.state, '', url)
                if (poll) {
                    window.htmx?.trigger(poll, 'htmx:abort')
                    poll.remove()
                    window.location.replace(url.href)
                } else if (dialog.matches('[data-report-storage-configuration-terminal]')) {
                    window.location.replace(url.href)
                }
            }
            dialog.querySelectorAll('form').forEach((form) => {
                form.reset()
                syncExactConfirmation(form.querySelector('[data-kaori-host-retirement-confirmation]'))
                syncStorageTrust(form)
                const retain = form.querySelector('input[name="historical_handling"][value="retain"]')
                if (retain instanceof HTMLInputElement) retain.dispatchEvent(new Event('change', { bubbles: true }))
            })
            dialog.querySelectorAll('input[type="password"]').forEach((input) => {
                input.value = ''
            })
        },
        true
    )

    document.addEventListener('click', (event) => {
        const target = event.target instanceof Element ? event.target : null
        if (!target) return

        const opener = target.closest(openSelector)
        if (opener) {
            event.preventDefault()
            // Opt-in native dialog transition keeps only one top-layer dialog
            // active while the browser owns focus containment and restoration.
            const current = opener.closest(dialogSelector)
            if (
                opener.matches('[data-kaori-dialog-transition]') &&
                current instanceof HTMLDialogElement &&
                current.open
            )
                current.close()
            openDialog(opener)
            return
        }

        const closer = target.closest(closeSelector)
        if (closer) {
            event.preventDefault()
            closeDialog(closer)
            return
        }

        const dialog = target.closest(dialogSelector)
        if (dialog instanceof HTMLDialogElement && event.target === dialog && dialog.open) {
            dialog.close()
        }
    })
})()
