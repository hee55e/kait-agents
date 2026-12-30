# Binding AI Browser Scripts
# Used for context pulling and element analysis

RICH_CONTEXT_SCRIPT = """
(function() {
    function getDeepActiveElement(root = document) {
        let el = root.activeElement;
        // Shadow DOM traverse
        while (el && el.shadowRoot && el.shadowRoot.activeElement) {
            el = el.shadowRoot.activeElement;
        }
        // Iframe traverse (same-origin only)
        if (el && el.tagName === 'IFRAME') {
            try {
                if (el.contentDocument && el.contentDocument.activeElement) {
                    return getDeepActiveElement(el.contentDocument);
                }
            } catch(e) { /* CORS */ }
        }
        return el;
    }

    try {
        let el = getDeepActiveElement();
        if (!el) el = document.body;

        const pageContext = {
            url: window.location.href,
            title: document.title,
            selection: window.getSelection().toString() // Capture selected text too
        };

        const elementContext = {
            tagName: el.tagName || 'BODY',
            id: el.id || '',
            className: el.className || '',
            name: (el.name) || '',
            type: (el.type) || '',
            placeholder: (el.placeholder) || '',
            value: (el.value) || '',
            ariaLabel: el.getAttribute('aria-label') || '',
            role: el.getAttribute('role') || ''
        };

        // ContentEditable & Textarea fallback
        if (el.isContentEditable || el.tagName === 'TEXTAREA') {
             // Prefer value for textarea, innerText for div
            const val = el.value || el.innerText || el.textContent || '';
            elementContext.value = val;
            elementContext.isContentEditable = el.isContentEditable;
        }

        let labelText = '';
        if (el.id) {
            const label = document.querySelector('label[for="' + el.id + '"]');
            if (label) labelText = label.innerText;
        }
        if (!labelText && el.getAttribute('aria-labelledby')) {
            const label = document.getElementById(el.getAttribute('aria-labelledby'));
            if (label) labelText = label ? label.innerText : '';
        }
        
        // Nearby Text Context (Get surrounding paragraphs)
        let container = el.parentElement;
        let nearbyText = '';
        if (container) {
             // Traverse up to find significant context
             if (container.innerText.length < 50 && container.parentElement) {
                 container = container.parentElement;
             }
             nearbyText = container.innerText.substring(0, 1000).replace(/\\s+/g, ' ').trim();
        }

        return {
            ...pageContext,
            ...elementContext,
            context: {
                label: labelText,
                nearby: nearbyText
            }
        };
    } catch (e) {
        return { error: e.toString(), url: window.location.href };
    }
})()
"""
