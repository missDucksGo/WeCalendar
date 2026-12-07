// JavaScript for Automation, run by calendar_writer.py with JSON on standard input.
function run() {
    ObjC.import('Foundation');
    const data = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile;
    const json = $.NSString.alloc.initWithDataEncoding(data, $.NSUTF8StringEncoding);
    writeEvent(Application('com.apple.iCal'), JSON.parse(ObjC.unwrap(json)));
}

function writeEvent(app, task) {
    const calendars = app.calendars().filter(calendar => calendar.name() === task.calendar);
    if (calendars.length === 0) throw new Error('calendar_missing');
    if (calendars.length > 1) throw new Error('calendar_ambiguous');
    const calendar = calendars[0];
    if (!calendar.writable()) throw new Error('calendar_readonly');

    const start = new Date(task.startMs);
    const end = new Date(task.endMs);
    const matching = calendar.events.whose({url: task.marker})();
    if (matching.length === 0) {
        // A single Calendar command creates the entry together with its retry marker.
        calendar.events.push(app.Event({
            summary: task.title, startDate: start, endDate: end,
            alldayEvent: task.allDay, description: task.notes, url: task.marker
        }));
        return;
    }
    if (matching.length > 1) throw new Error('duplicate_marker');

    const existing = matching[0];
    if (existing.alldayEvent() !== task.allDay) existing.alldayEvent = task.allDay;
    // Keep the range valid when moving an event across its previous start/end.
    if (start >= existing.endDate()) {
        existing.endDate = end;
        existing.startDate = start;
    } else {
        existing.startDate = start;
        existing.endDate = end;
    }
    existing.summary = task.title;
    existing.description = task.notes;
}
