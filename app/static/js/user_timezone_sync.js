;(() => {
    let syncPending = false

    const synchronizeBrowserTimezone = () => {
        const syncNode = document.getElementById('kaori-user-timezone-sync')
        if (!syncNode || syncNode.dataset.mode !== 'automatic') return

        const browserTimezone = Intl.DateTimeFormat().resolvedOptions().timeZone
        const storedTimezone = syncNode.dataset.timezone
        const syncUrl = syncNode.dataset.url
        const csrfToken = syncNode.dataset.csrf

        if (!browserTimezone || !syncUrl || browserTimezone === storedTimezone) return

        if (syncPending) return
        syncPending = true

        fetch(syncUrl, {
            method: 'POST',
            credentials: 'same-origin',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': csrfToken,
            },
            body: JSON.stringify({ timezone: browserTimezone }),
        })
            .then((response) => {
                if (!response.ok) {
                    throw new Error(`Timezone synchronization failed with status ${response.status}`)
                }
                return response.json()
            })
            .then((payload) => {
                syncPending = false
                if (payload.status === 'updated') window.location.reload()
            })
            .catch((error) => {
                syncPending = false
                console.warn('KAORI browser timezone synchronization failed.', error)
            })
    }

    document.addEventListener('DOMContentLoaded', synchronizeBrowserTimezone)
    document.body.addEventListener('kaori:general-settings-saved', synchronizeBrowserTimezone)
})()
