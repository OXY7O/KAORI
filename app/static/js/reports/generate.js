;(function () {
    'use strict'

    function parseBootstrap(documentRoot) {
        const bootstrap = documentRoot.getElementById('reports-generate-bootstrap')
        if (!bootstrap) {
            return null
        }

        try {
            return JSON.parse(bootstrap.textContent || '{}')
        } catch (error) {
            console.error('Unable to parse Reports Generate bootstrap state.', error)
            return null
        }
    }

    function initReportsGenerate(documentRoot) {
        const generateForm = documentRoot.getElementById('generate-report-form')
        if (!generateForm || generateForm.hasAttribute('data-reports-generate-initialized')) {
            return
        }

        const bootstrap = parseBootstrap(documentRoot)
        if (!bootstrap) {
            return
        }

        generateForm.setAttribute('data-reports-generate-initialized', 'true')

        const defaultSectionsByReportType = bootstrap.default_sections_by_report_type || {}
        const sectionOptionsByReportType = bootstrap.section_options_by_report_type || {}
        const reportTypeOptions = bootstrap.report_type_options || []
        const namespaceOptionsByCluster = bootstrap.namespace_options_by_cluster || {}
        const namespaceOptionsUrl = bootstrap.namespace_options_url || ''
        const namespaceRequests = new Set()
        const namespaceFailures = new Set()
        const hasRegisteredClusters = Boolean(bootstrap.has_clusters)
        const hasObjectStorageSystems = Boolean(bootstrap.has_object_storage_systems)
        const hasArtifactRegistries = Boolean(bootstrap.has_artifact_registries)
        const initialSelectedSections = Array.isArray(bootstrap.initial_sections) ? bootstrap.initial_sections : []
        const initialNamespace = bootstrap.initial_namespace || ''

        const reportTypeSelect = documentRoot.getElementById('report-type-select')
        const periodSelect = documentRoot.getElementById('period-select')
        const periodModeLabel = documentRoot.getElementById('period-mode-label')
        const outputFormatSelect = documentRoot.getElementById('output-format-select')
        const outputFormatContract = documentRoot.getElementById('output-format-contract')
        const outputFormatDefault = documentRoot.getElementById('output-format-default')
        const outputFormatSelected = documentRoot.getElementById('output-format-selected')
        const outputFormatPurpose = documentRoot.getElementById('output-format-purpose')
        const clusterSelect = documentRoot.getElementById('cluster-select')
        const namespaceSelect = documentRoot.getElementById('namespace-select')
        const objectStorageSystemSelect = documentRoot.getElementById('object-storage-system-select')
        const artifactRegistrySelect = documentRoot.getElementById('artifact-registry-select')
        const kubernetesScopeFields = documentRoot.getElementById('kubernetes-scope-fields')
        const objectStorageScopeFields = documentRoot.getElementById('object-storage-scope-fields')
        const artifactRegistryScopeFields = documentRoot.getElementById('artifact-registry-scope-fields')
        const scopeTipCopy = documentRoot.getElementById('scope-tip-copy')
        const namespaceOptionCount = documentRoot.getElementById('namespace-option-count')
        const reportNameInput = documentRoot.getElementById('report-name-input')
        const generateButton = documentRoot.getElementById('generate-report-button')
        const storageGenerationReady = Boolean(bootstrap.generation_allowed)
        const selectedSectionList = documentRoot.getElementById('selected-section-list')
        const selectedSectionCountBadge = documentRoot.getElementById('selected-section-count-badge')
        const selectedSectionValidation = documentRoot.getElementById('selected-section-validation')
        const selectAllSectionsButton = documentRoot.getElementById('select-all-sections')
        const resetDefaultSectionsButton = documentRoot.getElementById('reset-default-sections')
        const selectedReportLabel = documentRoot.getElementById('selected-report-label')
        const selectedReportDescription = documentRoot.getElementById('selected-report-description')
        const selectedReportScope = documentRoot.getElementById('selected-report-scope')
        const selectedReportCount = documentRoot.getElementById('selected-report-count')
        const previewReportType = documentRoot.getElementById('preview-report-type')
        const previewReportDescription = documentRoot.getElementById('preview-report-description')
        const previewReportIcon = documentRoot.getElementById('preview-report-icon')
        const previewReportName = documentRoot.getElementById('preview-report-name')
        const previewCluster = documentRoot.getElementById('preview-cluster')
        const previewNamespace = documentRoot.getElementById('preview-namespace')
        const previewPeriod = documentRoot.getElementById('preview-period')
        const previewSections = documentRoot.getElementById('preview-sections')
        const previewIncludedSections = documentRoot.getElementById('preview-included-sections')
        const previewSectionLabelTemplate = documentRoot.querySelector('[data-preview-section-label-template]')
        const previewOutputFormat = documentRoot.getElementById('preview-output-format')
        const previewReportScopeRequirement = documentRoot.getElementById('preview-report-scope-requirement')
        const previewReportSectionCount = documentRoot.getElementById('preview-report-section-count')
        const previewEligibilityStatus = documentRoot.getElementById('preview-eligibility-status')
        const previewEligibilityIcon = documentRoot.getElementById('preview-eligibility-icon')
        const previewEligibilityLabel = documentRoot.getElementById('preview-eligibility-label')
        const previewNextStepIcon = documentRoot.getElementById('preview-next-step-icon')
        const previewNextStepTitle = documentRoot.getElementById('preview-next-step-title')
        const previewNextStepDescription = documentRoot.getElementById('preview-next-step-description')
        const readinessScopeIcon = documentRoot.getElementById('readiness-scope-icon')
        const readinessScopeStatus = documentRoot.getElementById('readiness-scope-status')
        const readinessScopeDescription = documentRoot.getElementById('readiness-scope-description')
        const readinessSectionsIcon = documentRoot.getElementById('readiness-sections-icon')
        const readinessSectionsStatus = documentRoot.getElementById('readiness-sections-status')
        const readinessSectionsDescription = documentRoot.getElementById('readiness-sections-description')
        const readinessOverallStatus = documentRoot.getElementById('readiness-overall-status')
        const readinessOverallIcon = documentRoot.getElementById('readiness-overall-icon')
        const readinessOverallLabel = documentRoot.getElementById('readiness-overall-label')
        const readinessSummary = documentRoot.getElementById('readiness-summary')
        const readinessSummaryIcon = documentRoot.getElementById('readiness-summary-icon')
        const readinessSummaryText = documentRoot.getElementById('readiness-summary-text')
        const wizardPanels = Array.from(documentRoot.querySelectorAll('[data-wizard-panel]'))
        const wizardStepButtons = Array.from(documentRoot.querySelectorAll('[data-wizard-step-button]'))
        const wizardBackButton = documentRoot.getElementById('wizard-back-button')
        const wizardNextButton = documentRoot.getElementById('wizard-next-button')
        const wizardFooterTitle = documentRoot.getElementById('wizard-footer-title')
        const wizardFooterDescription = documentRoot.getElementById('wizard-footer-description')
        const wizardScopeValidation = documentRoot.getElementById('wizard-scope-validation')
        const wizardContractDomain = documentRoot.getElementById('wizard-contract-domain')
        const wizardContractScope = documentRoot.getElementById('wizard-contract-scope')
        const wizardContractFamily = documentRoot.getElementById('wizard-contract-family')
        const wizardContractFormat = documentRoot.getElementById('wizard-contract-format')
        const wizardContentGuidance = documentRoot.getElementById('wizard-content-guidance')

        if (!reportTypeSelect || !clusterSelect || !namespaceSelect || !selectedSectionList) {
            generateForm.removeAttribute('data-reports-generate-initialized')
            return
        }

        const wizardInitialStep = Number(generateForm.dataset.wizardInitialStep || '1')
        let currentWizardStep = Math.min(5, Math.max(1, wizardInitialStep))
        let highestVisitedWizardStep = currentWizardStep
        let overallRequestReady = Boolean(bootstrap.initial_request_ready)

        const selectedSectionsByReportType = {}
        Object.keys(defaultSectionsByReportType).forEach(function (reportType) {
            selectedSectionsByReportType[reportType] = defaultSectionsByReportType[reportType].slice()
        })

        if (initialSelectedSections.length > 0 || Boolean(bootstrap.has_validation_errors)) {
            // Invalid/empty POST selections must remain empty on rerender, not become defaults.
            const availableSections = new Set(
                (sectionOptionsByReportType[reportTypeSelect.value] || []).map(function (item) {
                    return item.value
                })
            )
            selectedSectionsByReportType[reportTypeSelect.value] = initialSelectedSections.filter(function (value) {
                return availableSections.has(value)
            })
        }

        function syncReadinessGlyph(wrapper, isReady) {
            if (!wrapper) return
            wrapper.querySelectorAll('[data-readiness-glyph]').forEach(function (glyph) {
                glyph.classList.toggle('hidden', glyph.dataset.readinessGlyph !== (isReady ? 'normal' : 'warning'))
            })
        }

        function setReadinessItemTone(icon, status, isReady) {
            if (icon) {
                icon.setAttribute(
                    'class',
                    isReady
                        ? 'flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-status-normal-soft text-status-normal'
                        : 'flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-status-warning-soft text-status-warning'
                )
            }

            if (!status) {
                return
            }

            status.className = isReady
                ? 'inline-flex min-h-6 shrink-0 items-center gap-1 rounded-md border border-status-normal-border bg-status-normal-soft px-2 py-0.5 text-xs font-semibold leading-4 text-status-normal-text'
                : 'inline-flex min-h-6 shrink-0 items-center gap-1 rounded-md border border-status-warning-border bg-status-warning-soft px-2 py-0.5 text-xs font-semibold leading-4 text-status-warning-text'

            const statusIcon = status.querySelector('[data-readiness-status-icon]')
            syncReadinessGlyph(statusIcon, isReady)
        }

        function setReadinessStatusLabel(status, label) {
            if (!status) {
                return
            }
            const statusLabel = status.querySelector('[data-readiness-status-label]')
            if (statusLabel) {
                statusLabel.textContent = label
            }
        }

        function syncWizardNavigation() {
            wizardStepButtons.forEach(function (button) {
                const step = Number(button.dataset.wizardStepButton || '1')
                const isCurrent = step === currentWizardStep
                const isVisited = step <= highestVisitedWizardStep
                const isReady = wizardStepIsReady(step)
                button.disabled = !isVisited
                button.setAttribute('aria-current', isCurrent ? 'step' : 'false')
                button.className = isCurrent
                    ? 'flex h-full min-h-14 w-full items-center gap-2 rounded-lg border border-kaori-primary/40 bg-kaori-soft px-3 py-2.5 text-left transition'
                    : 'flex h-full min-h-14 w-full items-center gap-2 rounded-lg border border-outline-subtle bg-surface-card px-3 py-2.5 text-left transition hover:border-kaori-primary/40 disabled:cursor-not-allowed disabled:opacity-60'

                const marker = button.querySelector('[data-wizard-step-marker]')
                if (marker) {
                    marker.className = isCurrent
                        ? 'inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-kaori-primary/30 bg-surface-card text-xs font-semibold text-kaori-primary'
                        : isVisited && isReady
                          ? 'inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-status-normal-border bg-status-normal-soft text-xs font-semibold text-status-normal-text'
                          : 'inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-outline-default bg-surface-hover text-xs font-semibold text-content-secondary'
                }

                const state = button.querySelector('[data-wizard-step-state]')
                if (state) {
                    state.textContent = wizardStepStateLabel(step, isCurrent, isVisited)
                }
            })
        }

        function syncOverallReadiness(isReady, blockers = []) {
            overallRequestReady = isReady
            const missingRequirements = blockers.length ? blockers.join(' and ') : 'required request inputs'
            const readyStatusClasses =
                'inline-flex min-h-6 shrink-0 items-center gap-1 rounded-md border border-status-normal-border bg-status-normal-soft px-2 py-0.5 text-xs font-semibold leading-4 text-status-normal-text'
            const warningStatusClasses =
                'inline-flex min-h-6 shrink-0 items-center gap-1 rounded-md border border-status-warning-border bg-status-warning-soft px-2 py-0.5 text-xs font-semibold leading-4 text-status-warning-text'

            if (readinessOverallStatus) {
                readinessOverallStatus.className = isReady ? readyStatusClasses : warningStatusClasses
            }
            if (readinessOverallIcon) {
                readinessOverallIcon.setAttribute('data-lucide', isReady ? 'circle-check' : 'triangle-alert')
                readinessOverallIcon.setAttribute(
                    'class',
                    isReady ? 'h-3 w-3 shrink-0 text-status-normal' : 'h-3 w-3 shrink-0 text-status-warning'
                )
            }
            if (readinessOverallLabel) {
                readinessOverallLabel.textContent = isReady ? 'Ready to Queue' : 'Action Required'
            }
            if (readinessSummary) {
                readinessSummary.className = isReady
                    ? 'mt-3 flex min-w-0 items-start gap-2 border-t border-outline-subtle pt-3 text-xs leading-5 text-status-normal-text'
                    : 'mt-3 flex min-w-0 items-start gap-2 border-t border-outline-subtle pt-3 text-xs leading-5 text-status-warning-text'
            }
            syncReadinessGlyph(readinessSummaryIcon, isReady)
            if (readinessSummaryText) {
                readinessSummaryText.textContent = isReady
                    ? 'Scope and artifact requirements are valid. The request is ready to queue.'
                    : storageGenerationReady
                      ? `Complete ${missingRequirements} before creating the request.`
                      : 'Artifact storage is unavailable. Restore storage connectivity before creating a report.'
            }
            if (previewEligibilityStatus) {
                previewEligibilityStatus.className = isReady ? readyStatusClasses : warningStatusClasses
            }
            syncReadinessGlyph(previewEligibilityIcon, isReady)
            if (previewEligibilityLabel) {
                previewEligibilityLabel.textContent = isReady ? 'Ready to Queue' : 'Action Required'
            }
            if (previewNextStepIcon) {
                const icon = previewNextStepIcon.querySelector('[data-lucide]')
                if (icon) {
                    icon.setAttribute('data-lucide', isReady ? 'arrow-right' : 'list-checks')
                }
            }
            if (previewNextStepTitle) {
                previewNextStepTitle.textContent = isReady ? 'Ready to Queue' : 'Complete Required Inputs'
            }
            if (previewNextStepDescription) {
                previewNextStepDescription.textContent = isReady
                    ? 'The governed request will be saved and queued on the canonical Reports worker.'
                    : storageGenerationReady
                      ? `Complete ${missingRequirements} before continuing.`
                      : 'Restore artifact storage connectivity before creating and queueing a report.'
            }
            syncWizardNavigation()
        }

        function getReportTypeOption() {
            return (
                reportTypeOptions.find(function (item) {
                    return item.value === reportTypeSelect.value
                }) || reportTypeOptions[0]
            )
        }

        function getSelectedSections() {
            return selectedSectionsByReportType[reportTypeSelect.value] || []
        }

        function setSelectedSections(sections) {
            selectedSectionsByReportType[reportTypeSelect.value] = sections.slice()
        }

        function updateSelectedSectionFromCheckbox(checkbox) {
            const selected = new Set(getSelectedSections())
            if (checkbox.checked) {
                selected.add(checkbox.value)
            } else {
                selected.delete(checkbox.value)
            }
            setSelectedSections(Array.from(selected))
            syncSectionCount()
            syncClusterGuard()
        }

        function syncSectionCount() {
            const selectedSections = getSelectedSections()
            const selectedCount = selectedSections.length
            const sectionLabel = selectedCount === 1 ? 'Section' : 'Sections'
            const sectionOptions = sectionOptionsByReportType[reportTypeSelect.value] || []
            const selectedLabels = sectionOptions
                .filter(function (section) {
                    return selectedSections.includes(section.value)
                })
                .map(function (section) {
                    return section.label
                })
            const reportType = getReportTypeOption()
            const inventoryContractLocked = reportType && reportType.family === 'inventory'
            const sectionStateLabel = inventoryContractLocked ? 'Locked' : 'Selected'

            if (selectedSectionCountBadge) {
                selectedSectionCountBadge.textContent = selectedCount + ' ' + sectionStateLabel
            }
            if (selectedReportCount) {
                selectedReportCount.textContent = selectedCount + ' ' + sectionLabel
            }
            if (previewReportSectionCount) {
                previewReportSectionCount.textContent = selectedCount + ' ' + sectionLabel
            }
            if (previewSections) {
                previewSections.textContent = selectedCount + ' ' + sectionStateLabel
            }
            if (previewIncludedSections) {
                const labels = selectedLabels.length ? selectedLabels : ['No sections selected.']
                previewIncludedSections.replaceChildren(
                    ...labels.map(function (label) {
                        const item = document.createElement('li')
                        item.className = 'min-w-0 max-w-full'
                        if (selectedLabels.length && previewSectionLabelTemplate) {
                            const content = previewSectionLabelTemplate.content.cloneNode(true)
                            const name = content.querySelector('.kaori-semantic-label > span')
                            if (name) {
                                name.textContent = label
                                item.appendChild(content)
                                return item
                            }
                        }
                        const name = document.createElement('span')
                        name.className = 'text-xs leading-5 text-content-muted'
                        name.textContent = label
                        item.appendChild(name)
                        return item
                    })
                )
            }
            if (selectedSectionValidation) {
                selectedSectionValidation.classList.toggle('hidden', selectedCount > 0)
            }
            setReadinessItemTone(readinessSectionsIcon, readinessSectionsStatus, selectedCount > 0)
            setReadinessStatusLabel(readinessSectionsStatus, selectedCount > 0 ? 'Content Ready' : 'Selection Required')
            if (readinessSectionsDescription) {
                readinessSectionsDescription.textContent =
                    selectedCount > 0
                        ? 'At least one report section is selected for this request.'
                        : 'Select at least one report section before creating the request.'
            }
            syncClusterGuard()
        }

        function setElementVisibility(element, isVisible) {
            if (!element) {
                return
            }
            element.classList.toggle('hidden', !isVisible)
        }

        function renderSectionList() {
            const reportType = getReportTypeOption()
            const inventoryContractLocked = reportType && reportType.family === 'inventory'
            if (inventoryContractLocked) {
                setSelectedSections((defaultSectionsByReportType[reportTypeSelect.value] || []).slice())
            }
            const selectedSections = new Set(getSelectedSections())
            const selectedOptions = sectionOptionsByReportType[reportTypeSelect.value] || []

            selectedSectionList.className = inventoryContractLocked
                ? 'grid gap-3 sm:grid-cols-2 xl:grid-cols-3'
                : 'grid gap-3 sm:grid-cols-2'
            selectedSectionList.replaceChildren()

            selectedOptions.forEach(function (section) {
                if (inventoryContractLocked) {
                    const row = document.createElement('div')
                    row.className =
                        'flex min-w-0 items-start gap-3 rounded-lg border border-outline-subtle bg-surface-subtle p-4'
                    const marker = document.createElement('span')
                    marker.className =
                        'inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-kaori-soft text-kaori-primary'
                    const markerIcon = document.createElement('i')
                    markerIcon.setAttribute('data-lucide', 'file-spreadsheet')
                    markerIcon.className = 'h-3.5 w-3.5'
                    markerIcon.setAttribute('aria-hidden', 'true')
                    marker.appendChild(markerIcon)
                    const input = document.createElement('input')
                    input.type = 'hidden'
                    input.name = 'sections'
                    input.value = section.value
                    const content = document.createElement('div')
                    content.className = 'min-w-0'
                    const title = document.createElement('p')
                    title.className = 'text-sm font-semibold text-content-primary'
                    title.textContent = section.label
                    const description = document.createElement('p')
                    description.className = 'mt-0.5 text-xs leading-5 text-content-muted'
                    description.textContent = section.description
                    content.appendChild(title)
                    content.appendChild(description)
                    row.appendChild(marker)
                    row.appendChild(input)
                    row.appendChild(content)
                    selectedSectionList.appendChild(row)
                    return
                }

                const label = document.createElement('label')
                label.className =
                    'flex min-w-0 cursor-pointer items-start gap-3 rounded-lg border border-outline-subtle bg-surface-card p-4 transition hover:border-kaori-primary/40 hover:bg-kaori-soft/30 focus-within:ring-1 focus-within:ring-kaori-primary/30'
                const input = document.createElement('input')
                input.type = 'checkbox'
                input.name = 'sections'
                input.value = section.value
                input.checked = selectedSections.has(section.value)
                input.className =
                    'mt-0.5 h-4 w-4 shrink-0 rounded border-outline-default bg-surface-card text-kaori-primary focus:ring-kaori-primary/20'
                input.addEventListener('change', function () {
                    updateSelectedSectionFromCheckbox(input)
                })
                const content = document.createElement('span')
                content.className = 'min-w-0'
                const title = document.createElement('span')
                title.className = 'block text-sm font-semibold text-content-primary'
                title.textContent = section.label
                const description = document.createElement('span')
                description.className = 'mt-0.5 block text-xs leading-5 text-content-muted'
                description.textContent = section.description
                content.appendChild(title)
                content.appendChild(description)
                label.appendChild(input)
                label.appendChild(content)
                selectedSectionList.appendChild(label)
            })

            const selectionActions = documentRoot.getElementById('section-selection-actions')
            const contractNote = documentRoot.getElementById('section-contract-note')
            setElementVisibility(selectionActions, !inventoryContractLocked)
            if (contractNote) {
                contractNote.textContent = inventoryContractLocked
                    ? 'Inventory workbook structure is locked by the report contract.'
                    : 'Choose the analytics sections included in this artifact.'
            }
            syncSectionCount()
            if (window.lucide) {
                window.lucide.createIcons()
            }
        }

        function syncOutputFormatMode() {
            if (!outputFormatSelect) {
                return
            }
            const reportType = getReportTypeOption()
            const allowedFormats =
                reportType && Array.isArray(reportType.allowed_formats) ? reportType.allowed_formats : []
            const primaryFormat = reportType && reportType.primary_format ? reportType.primary_format : ''
            Array.from(outputFormatSelect.options).forEach(function (option) {
                const isAllowed = allowedFormats.includes(option.value)
                option.disabled = !isAllowed
                option.hidden = !isAllowed
            })
            if (!allowedFormats.includes(outputFormatSelect.value)) {
                outputFormatSelect.value = primaryFormat
            }
            if (outputFormatContract) {
                outputFormatContract.textContent = allowedFormats
                    .map(function (format) {
                        return format.toUpperCase()
                    })
                    .join(' · ')
            }
            if (outputFormatDefault) {
                outputFormatDefault.textContent = primaryFormat ? primaryFormat.toUpperCase() : '—'
            }
            const selectedFormat = outputFormatSelect.value
            if (outputFormatSelected) {
                if (selectedFormat === 'csv') {
                    outputFormatSelected.textContent = 'CSV Export'
                } else if (selectedFormat === 'xlsx') {
                    outputFormatSelected.textContent = 'XLSX Workbook'
                } else {
                    outputFormatSelected.textContent = 'PDF Publication'
                }
            }
            if (outputFormatPurpose) {
                if (selectedFormat === 'csv') {
                    outputFormatPurpose.textContent =
                        'Flat machine-readable evidence export for downstream analysis and audit.'
                } else if (selectedFormat === 'xlsx') {
                    outputFormatPurpose.textContent =
                        reportType && reportType.family === 'analytics'
                            ? 'Governed analytical workbook for drill-down, filtering, trends, and evidence review.'
                            : 'Governed workbook preserving inventory structure and tabular review.'
                } else {
                    outputFormatPurpose.textContent =
                        'Governed analytical publication for review, evidence, and operational communication.'
                }
            }
            if (previewOutputFormat && outputFormatSelect.options[outputFormatSelect.selectedIndex]) {
                previewOutputFormat.textContent =
                    outputFormatSelect.options[outputFormatSelect.selectedIndex].text.trim()
            }
        }

        function syncPeriodMode() {
            if (!periodSelect) {
                return
            }
            const reportType = getReportTypeOption()
            const isInventoryReport = reportType && reportType.family === 'inventory'
            Array.from(periodSelect.options).forEach(function (option) {
                option.hidden = isInventoryReport ? option.value !== 'snapshot' : option.value === 'snapshot'
            })
            if (isInventoryReport) {
                periodSelect.value = 'snapshot'
            } else if (periodSelect.value === 'snapshot') {
                periodSelect.value = '30d'
            }
            if (periodModeLabel) {
                periodModeLabel.textContent = isInventoryReport ? 'Snapshot' : 'Time Range'
            }
            if (previewPeriod && periodSelect.options[periodSelect.selectedIndex]) {
                previewPeriod.textContent = periodSelect.options[periodSelect.selectedIndex].text.trim()
            }
        }

        function getDefaultReportName() {
            const reportType = getReportTypeOption()
            const periodLabel =
                periodSelect && periodSelect.options[periodSelect.selectedIndex]
                    ? periodSelect.options[periodSelect.selectedIndex].text.trim()
                    : 'Report Period'
            return reportType.label + ' - ' + periodLabel
        }

        function syncPreviewReportName() {
            if (!previewReportName) {
                return
            }
            previewReportName.textContent =
                reportNameInput && reportNameInput.value.trim() ? reportNameInput.value.trim() : getDefaultReportName()
        }

        function syncReportTypeSummary() {
            const reportType = getReportTypeOption()
            const selectedSections = getSelectedSections()
            const sectionLabel = selectedSections.length === 1 ? 'Section' : 'Sections'
            const scopeLabel =
                reportType.scope_asset_type === 'object_storage_system'
                    ? 'Object Storage System'
                    : reportType.scope_asset_type === 'registry_integration'
                      ? 'Artifact Registry'
                      : 'Kubernetes Cluster'
            if (selectedReportLabel) selectedReportLabel.textContent = reportType.label
            if (selectedReportDescription) selectedReportDescription.textContent = reportType.description
            if (selectedReportScope) selectedReportScope.textContent = scopeLabel
            if (selectedReportCount) selectedReportCount.textContent = selectedSections.length + ' ' + sectionLabel
            if (wizardContractDomain) {
                wizardContractDomain.textContent = (reportType.domain || 'kubernetes')
                    .replace(/_/g, ' ')
                    .replace(/\b\w/g, function (character) {
                        return character.toUpperCase()
                    })
            }
            if (wizardContractScope) wizardContractScope.textContent = scopeLabel
            if (wizardContractFamily)
                wizardContractFamily.textContent = reportType.family === 'inventory' ? 'Inventory' : 'Analytics'
            if (wizardContractFormat)
                wizardContractFormat.textContent = (reportType.primary_format || 'pdf').toUpperCase()
            if (wizardContentGuidance) {
                wizardContentGuidance.textContent =
                    reportType.family === 'inventory'
                        ? 'Inventory content is contract-locked for consistent workbook structure.'
                        : 'Analytics content is selectable; keep at least one published section selected.'
            }
            if (previewReportType) previewReportType.textContent = reportType.label
            if (previewReportDescription) previewReportDescription.textContent = reportType.description
            if (previewReportScopeRequirement) previewReportScopeRequirement.textContent = scopeLabel
            if (previewReportIcon) previewReportIcon.setAttribute('data-lucide', reportType.icon || 'file-text')
            syncPreviewReportName()
        }

        function updateNamespaceOptions(selectedValue) {
            const clusterId = clusterSelect.value
            const known = Object.prototype.hasOwnProperty.call(namespaceOptionsByCluster, clusterId)
            const namespaces = namespaceOptionsByCluster[clusterId] || []
            const normalizedSelectedValue = selectedValue || ''
            namespaceSelect.replaceChildren()
            const allNamespacesOption = document.createElement('option')
            allNamespacesOption.value = ''
            allNamespacesOption.textContent = 'All Namespaces'
            namespaceSelect.appendChild(allNamespacesOption)
            namespaces.forEach(function (namespace) {
                const option = document.createElement('option')
                option.value = namespace
                option.textContent = namespace
                namespaceSelect.appendChild(option)
            })
            namespaceSelect.value = namespaces.includes(normalizedSelectedValue) ? normalizedSelectedValue : ''
            namespaceSelect.disabled = !clusterId || !known
            if (namespaceOptionCount) {
                namespaceOptionCount.classList.toggle('hidden', !clusterId)
                namespaceOptionCount.textContent = !clusterId
                    ? ''
                    : !known
                      ? namespaceFailures.has(clusterId)
                          ? 'Unable to load · select another cluster and retry'
                          : 'Loading namespaces…'
                      : namespaces.length + ' available'
            }
            if (!clusterId || known || !namespaceOptionsUrl || namespaceRequests.has(clusterId)) {
                return
            }
            namespaceFailures.delete(clusterId)
            namespaceRequests.add(clusterId)
            fetch(namespaceOptionsUrl + '?cluster_id=' + encodeURIComponent(clusterId), {
                credentials: 'same-origin',
            })
                .then(function (response) {
                    if (!response.ok) throw new Error('Namespace options unavailable')
                    return response.json()
                })
                .then(function (payload) {
                    if (payload.cluster_id !== clusterId || !Array.isArray(payload.namespaces)) {
                        throw new Error('Invalid namespace response')
                    }
                    namespaceOptionsByCluster[clusterId] = payload.namespaces
                    if (clusterSelect.value === clusterId) {
                        updateNamespaceOptions('')
                        syncClusterGuard()
                    }
                })
                .catch(function () {
                    namespaceFailures.add(clusterId)
                    if (clusterSelect.value === clusterId) {
                        updateNamespaceOptions('')
                        syncClusterGuard()
                    }
                })
                .finally(function () {
                    namespaceRequests.delete(clusterId)
                })
        }

        function scopeSelectionIsReady() {
            const reportType = getReportTypeOption()
            const scopeType =
                reportType && reportType.scope_asset_type ? reportType.scope_asset_type : 'kubernetes_cluster'

            if (scopeType === 'object_storage_system') {
                return Boolean(objectStorageSystemSelect && objectStorageSystemSelect.value)
            }
            if (scopeType === 'registry_integration') {
                return Boolean(artifactRegistrySelect && artifactRegistrySelect.value)
            }
            if (reportType && reportType.requires_cluster === false) {
                return true
            }
            return Boolean(clusterSelect && clusterSelect.value)
        }

        function syncClusterGuard() {
            const reportType = getReportTypeOption()
            const scopeType =
                reportType && reportType.scope_asset_type ? reportType.scope_asset_type : 'kubernetes_cluster'
            const objectStorageScope = scopeType === 'object_storage_system'
            const artifactRegistryScope = scopeType === 'registry_integration'
            if (kubernetesScopeFields)
                kubernetesScopeFields.classList.toggle('hidden', objectStorageScope || artifactRegistryScope)
            if (objectStorageScopeFields) objectStorageScopeFields.classList.toggle('hidden', !objectStorageScope)
            if (artifactRegistryScopeFields)
                artifactRegistryScopeFields.classList.toggle('hidden', !artifactRegistryScope)
            const hasSelectedSections = getSelectedSections().length > 0
            const scopeReady = scopeSelectionIsReady()
            const shouldBlock = !scopeReady || !hasSelectedSections || !storageGenerationReady
            const readinessBlockers = []
            if (!scopeReady) {
                readinessBlockers.push(
                    objectStorageScope
                        ? 'Object Storage system scope'
                        : artifactRegistryScope
                          ? 'Artifact Registry scope'
                          : 'Kubernetes cluster scope'
                )
            }
            if (!hasSelectedSections) {
                readinessBlockers.push('report section selection')
            }

            if (wizardScopeValidation) {
                wizardScopeValidation.classList.toggle('hidden', scopeReady)
                wizardScopeValidation.textContent = objectStorageScope
                    ? 'Select one registered Object Storage system before continuing.'
                    : artifactRegistryScope
                      ? 'Select one active Artifact Registry integration before continuing.'
                      : 'Select one validated Kubernetes cluster before continuing.'
            }
            setElementVisibility(kubernetesScopeFields, !objectStorageScope && !artifactRegistryScope)
            setElementVisibility(objectStorageScopeFields, objectStorageScope)
            setElementVisibility(artifactRegistryScopeFields, artifactRegistryScope)
            if (clusterSelect) clusterSelect.disabled = objectStorageScope || artifactRegistryScope
            if (namespaceSelect)
                namespaceSelect.disabled =
                    objectStorageScope ||
                    artifactRegistryScope ||
                    !clusterSelect.value ||
                    !Object.prototype.hasOwnProperty.call(namespaceOptionsByCluster, clusterSelect.value)
            if (objectStorageSystemSelect) objectStorageSystemSelect.disabled = !objectStorageScope
            if (artifactRegistrySelect) artifactRegistrySelect.disabled = !artifactRegistryScope

            const clusterLabel =
                clusterSelect && clusterSelect.options[clusterSelect.selectedIndex]
                    ? clusterSelect.options[clusterSelect.selectedIndex].text.trim()
                    : 'Select Cluster'
            const systemLabel =
                objectStorageSystemSelect && objectStorageSystemSelect.options[objectStorageSystemSelect.selectedIndex]
                    ? objectStorageSystemSelect.options[objectStorageSystemSelect.selectedIndex].text.trim()
                    : 'Select Object Storage System'
            const registryLabel =
                artifactRegistrySelect && artifactRegistrySelect.options[artifactRegistrySelect.selectedIndex]
                    ? artifactRegistrySelect.options[artifactRegistrySelect.selectedIndex].text.trim()
                    : 'Select Artifact Registry'
            const namespaceValue =
                namespaceSelect && namespaceSelect.value
                    ? namespaceSelect.options[namespaceSelect.selectedIndex].text.trim()
                    : 'All Namespaces'

            setReadinessItemTone(readinessScopeIcon, readinessScopeStatus, scopeReady)
            setReadinessStatusLabel(
                readinessScopeStatus,
                scopeReady
                    ? 'Scope Ready'
                    : objectStorageScope
                      ? 'Select Object Storage System'
                      : artifactRegistryScope
                        ? 'Select Artifact Registry'
                        : 'Select Cluster'
            )
            if (readinessScopeDescription) {
                readinessScopeDescription.textContent = objectStorageScope
                    ? hasObjectStorageSystems
                        ? 'Select one registered Object Storage system for this report.'
                        : 'Register at least one Object Storage system before creating Object Storage reports.'
                    : artifactRegistryScope
                      ? hasArtifactRegistries
                          ? 'Select one active Artifact Registry integration for this report.'
                          : 'Register at least one Artifact Registry integration before creating Registry reports.'
                      : hasRegisteredClusters
                        ? 'Select one validated Kubernetes cluster for this report.'
                        : 'Register at least one Kubernetes cluster before creating Kubernetes reports.'
            }
            if (scopeTipCopy) {
                scopeTipCopy.textContent = objectStorageScope
                    ? 'One registered storage system; no cluster or namespace scope.'
                    : artifactRegistryScope
                      ? 'One active registry; committed KAORI evidence only.'
                      : 'One cluster; optionally narrow by namespace.'
            }
            if (selectedReportScope)
                selectedReportScope.textContent = objectStorageScope
                    ? 'Object Storage System'
                    : artifactRegistryScope
                      ? 'Artifact Registry'
                      : 'Kubernetes Cluster'
            if (previewReportScopeRequirement) {
                previewReportScopeRequirement.textContent = objectStorageScope
                    ? 'Object Storage System Required'
                    : artifactRegistryScope
                      ? 'Artifact Registry Required'
                      : 'Selected Cluster Required'
            }
            if (previewCluster)
                previewCluster.textContent = objectStorageScope
                    ? systemLabel
                    : artifactRegistryScope
                      ? registryLabel
                      : clusterLabel
            if (previewNamespace)
                previewNamespace.textContent = objectStorageScope
                    ? 'System Scope'
                    : artifactRegistryScope
                      ? 'Integration Scope'
                      : namespaceValue

            syncOverallReadiness(!shouldBlock, readinessBlockers)
            if (window.lucide) window.lucide.createIcons()
            if (!generateButton) return
            // Readiness remains advisory in the browser. The backend owns the
            // authoritative request validation so stale DOM state cannot block
            // an otherwise valid report request.
            generateButton.disabled = false
            const submitVisibilityClass = currentWizardStep === 5 ? 'inline-flex' : 'hidden'
            generateButton.className =
                submitVisibilityClass +
                ' min-h-9 items-center justify-center gap-2 rounded-lg bg-kaori-primary px-5 text-sm font-semibold text-white transition hover:bg-kaori-primary-dark focus:outline-none focus:ring-2 focus:ring-kaori-primary/20'
        }

        function wizardScopeIsReady() {
            return scopeSelectionIsReady()
        }

        function wizardArtifactIsReady() {
            const reportType = getReportTypeOption()
            const allowedFormats =
                reportType && Array.isArray(reportType.allowed_formats) ? reportType.allowed_formats : []
            return Boolean(outputFormatSelect && allowedFormats.includes(outputFormatSelect.value))
        }

        function wizardStepIsReady(step) {
            if (step === 1) return Boolean(reportTypeSelect.value)
            if (step === 2) return wizardScopeIsReady()
            if (step === 3) return wizardArtifactIsReady()
            if (step === 4) return getSelectedSections().length > 0
            return overallRequestReady
        }

        function wizardStepStateLabel(step, isCurrent, isVisited) {
            if (isCurrent) {
                if (step === 5) return overallRequestReady ? 'Current · Ready to Queue' : 'Current · Review Required'
                if (step === 3 && !storageGenerationReady) return 'Current · Storage Needs Review'
                return wizardStepIsReady(step) ? 'Current · Ready' : 'Current · Action Required'
            }
            if (isVisited) {
                if (step === 3 && !storageGenerationReady) return 'Storage Needs Review'
                return wizardStepIsReady(step) ? 'Complete' : 'Needs Attention'
            }
            const pendingLabels = {
                1: 'Choose report',
                2: 'Bind target',
                3: 'Choose output',
                4: 'Select sections',
                5: 'Validate request',
            }
            return pendingLabels[step] || 'Pending'
        }

        function showWizardStep(step, focusPanel) {
            const nextStep = Math.min(5, Math.max(1, step))
            if (nextStep > highestVisitedWizardStep) return
            if (nextStep === 5) {
                // Refresh readiness while the current step is still stable.
                // Updating currentWizardStep first can leave the wizard half
                // transitioned if readiness rendering raises an exception.
                syncClusterGuard()
            }
            currentWizardStep = nextStep
            wizardPanels.forEach(function (panel) {
                panel.classList.toggle('hidden', Number(panel.dataset.wizardPanel) !== currentWizardStep)
            })
            if (wizardBackButton) {
                wizardBackButton.classList.toggle('hidden', currentWizardStep === 1)
                wizardBackButton.classList.toggle('inline-flex', currentWizardStep !== 1)
            }
            if (wizardNextButton) {
                wizardNextButton.classList.toggle('hidden', currentWizardStep === 5)
                wizardNextButton.classList.toggle('inline-flex', currentWizardStep !== 5)
            }
            if (generateButton) {
                generateButton.classList.toggle('hidden', currentWizardStep !== 5)
                generateButton.classList.toggle('inline-flex', currentWizardStep === 5)
            }
            const footerTitles = {
                1: 'Step 1 of 5 · Report Contract',
                2: 'Step 2 of 5 · Infrastructure Scope',
                3: 'Step 3 of 5 · Artifact Contract',
                4: 'Step 4 of 5 · Report Content',
                5: 'Step 5 of 5 · Review & Queue',
            }
            const footerDescriptions = {
                1: 'Choose a report contract. You can go back and change previous steps before queueing.',
                2: 'Bind the report to its required infrastructure asset and period boundary.',
                3: 'Choose an allowed artifact format and review publication readiness.',
                4: 'Confirm the contract-locked or selected section set included in the artifact.',
                5: 'Nothing has been saved yet. Review the full request, then create and queue it once.',
            }
            if (wizardFooterTitle) wizardFooterTitle.textContent = footerTitles[currentWizardStep]
            if (wizardFooterDescription) wizardFooterDescription.textContent = footerDescriptions[currentWizardStep]
            syncWizardNavigation()
            if (focusPanel) {
                const panel = wizardPanels.find(function (item) {
                    return Number(item.dataset.wizardPanel) === currentWizardStep
                })
                if (panel) {
                    panel.setAttribute('tabindex', '-1')
                    panel.focus({ preventScroll: false })
                }
            }
            if (window.lucide) window.lucide.createIcons()
        }

        function validateWizardStep(step) {
            const isReady = wizardStepIsReady(step)
            if (step === 2 && wizardScopeValidation) wizardScopeValidation.classList.toggle('hidden', isReady)
            if (step === 4 && selectedSectionValidation) selectedSectionValidation.classList.toggle('hidden', isReady)
            if (isReady) return true
            if (step === 2) {
                const reportType = getReportTypeOption()
                const target =
                    reportType.scope_asset_type === 'object_storage_system'
                        ? objectStorageSystemSelect
                        : reportType.scope_asset_type === 'registry_integration'
                          ? artifactRegistrySelect
                          : clusterSelect
                if (target) target.focus()
            } else if (step === 4) {
                const firstSection = selectedSectionList.querySelector('input[type="checkbox"]')
                if (firstSection) firstSection.focus()
            }
            syncWizardNavigation()
            return false
        }

        function syncForm() {
            syncOutputFormatMode()
            syncPeriodMode()
            syncReportTypeSummary()
            renderSectionList()
            syncClusterGuard()
        }

        reportTypeSelect.addEventListener('change', function () {
            highestVisitedWizardStep = 1
            syncForm()
            showWizardStep(1, false)
        })
        function syncClusterSelection() {
            updateNamespaceOptions('')
            syncClusterGuard()
        }
        clusterSelect.addEventListener('input', syncClusterSelection)
        clusterSelect.addEventListener('change', syncClusterSelection)
        if (objectStorageSystemSelect) objectStorageSystemSelect.addEventListener('change', syncClusterGuard)
        if (artifactRegistrySelect) artifactRegistrySelect.addEventListener('change', syncClusterGuard)
        if (outputFormatSelect) outputFormatSelect.addEventListener('change', syncOutputFormatMode)
        if (periodSelect) {
            periodSelect.addEventListener('change', function () {
                if (previewPeriod)
                    previewPeriod.textContent = periodSelect.options[periodSelect.selectedIndex].text.trim()
                syncPreviewReportName()
            })
        }
        namespaceSelect.addEventListener('change', syncClusterGuard)
        if (reportNameInput) reportNameInput.addEventListener('input', syncPreviewReportName)
        if (selectAllSectionsButton) {
            selectAllSectionsButton.addEventListener('click', function () {
                const allSections = (sectionOptionsByReportType[reportTypeSelect.value] || []).map(function (section) {
                    return section.value
                })
                setSelectedSections(allSections)
                renderSectionList()
                syncReportTypeSummary()
                syncClusterGuard()
            })
        }
        if (resetDefaultSectionsButton) {
            resetDefaultSectionsButton.addEventListener('click', function () {
                setSelectedSections(defaultSectionsByReportType[reportTypeSelect.value] || [])
                renderSectionList()
                syncReportTypeSummary()
                syncClusterGuard()
            })
        }
        if (wizardBackButton) {
            wizardBackButton.addEventListener('click', function () {
                showWizardStep(currentWizardStep - 1, true)
            })
        }
        if (wizardNextButton) {
            wizardNextButton.addEventListener('click', function () {
                if (!validateWizardStep(currentWizardStep)) return
                highestVisitedWizardStep = Math.max(highestVisitedWizardStep, currentWizardStep + 1)
                showWizardStep(currentWizardStep + 1, true)
            })
        }
        wizardStepButtons.forEach(function (button) {
            button.addEventListener('click', function () {
                const step = Number(button.dataset.wizardStepButton || '1')
                if (step <= highestVisitedWizardStep) showWizardStep(step, true)
            })
        })
        generateForm.addEventListener('submit', function (event) {
            if (currentWizardStep !== 5) {
                event.preventDefault()
                if (validateWizardStep(currentWizardStep)) {
                    highestVisitedWizardStep = Math.max(highestVisitedWizardStep, currentWizardStep + 1)
                    showWizardStep(currentWizardStep + 1, true)
                }
                return
            }
            // Do not hard-gate the final POST with client-side readiness.
            // create_report_request()/validate_form_state() is authoritative
            // and returns concrete scope/section errors when the request is invalid.
            syncWizardNavigation()
        })

        updateNamespaceOptions(initialNamespace)
        syncForm()
        showWizardStep(currentWizardStep, false)
        if (periodSelect && previewPeriod) {
            previewPeriod.textContent = periodSelect.options[periodSelect.selectedIndex].text.trim()
        }
        if (outputFormatSelect && previewOutputFormat) {
            previewOutputFormat.textContent = outputFormatSelect.options[outputFormatSelect.selectedIndex].text.trim()
        }
    }

    function initialize() {
        initReportsGenerate(document)
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initialize, { once: true })
    } else {
        initialize()
    }

    document.addEventListener('htmx:afterSwap', initialize)
})()
