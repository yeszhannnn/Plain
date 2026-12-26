/* jQuery UI Datepicker reads only these validated ISO date properties.
 * Plain owns the host and the saving, and its own choice stays under the calendar. */
PlainComponents.register("date", function (host, props, choose) {
    const dates = options => new Set(options.filter(s => /^\d{4}-\d\d-\d\d$/.test(s)));
    let allowed = dates(props.options);
    const focus = () => host.querySelector("a.ui-state-active")?.focus();
    const calendar = jQuery(host).datepicker({
        dateFormat: "yy-mm-dd",
        defaultDate: props.value,
        beforeShowDay(date) {
            return [allowed.has(jQuery.datepicker.formatDate("yy-mm-dd", date)), ""];
        },
        onSelect(value) {
            if (choose(value)) requestAnimationFrame(focus);
        }
    });
    host.setAttribute("role", "group");
    host.setAttribute("aria-label", props.label);
    return {
        update(next) {
            const focused = host.contains(document.activeElement);
            allowed = dates(next.options);
            calendar.datepicker("setDate", next.value);
            host.setAttribute("aria-label", next.label);
            if (focused) focus();
        },
        focus,
        dispose() {
            calendar.datepicker("destroy");
        }
    };
});
