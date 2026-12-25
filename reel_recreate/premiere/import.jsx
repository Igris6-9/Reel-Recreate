/* Returns "wait", "ok:message" or "error:message". */
function reelRecreateFind(project, wanted) {
    for (var i = 0; i < project.sequences.numSequences; i++) {
        if (project.sequences[i].name === wanted) { return project.sequences[i]; }
    }
    return null;
}

/* Brings a template into the open project. The first name in request.timelines is the one to work in. */
function reelRecreateImport(request) {
    if (!app.isDocumentOpen()) { return "wait"; }
    var project = app.project, main = reelRecreateFind(project, request.timelines[0]);
    if (main) {
        project.openSequence(main.sequenceID);
        return "ok:Already in this Premiere project, so it was opened.";
    }
    if (!new File(request.file).exists) { return "error:The template file is missing."; }
    project.importFiles([request.file], true, project.rootItem.createBin(request.name + " - by Vineet"), false);
    main = reelRecreateFind(project, request.timelines[0]);
    if (!main) { return "error:Premiere did not accept the template."; }
    for (var i = request.timelines.length - 1; i >= 0; i--) {
        var timeline = reelRecreateFind(project, request.timelines[i]);
        if (timeline) { project.openSequence(timeline.sequenceID); }
    }
    return "ok:Opened in your Premiere project.";
}

function reelRecreateRun(request) {
    try {
        return reelRecreateImport(request);
    } catch (e) {
        return "error:" + e.toString();
    }
}
