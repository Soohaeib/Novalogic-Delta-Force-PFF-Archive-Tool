(function () {
    'use strict';

    const invoke = window.__TAURI__.core.invoke;

    async function call(cmd, args) {
        try {
            return await invoke(cmd, args);
        } catch (err) {
            return { error: typeof err === 'string' ? err : (err?.message || String(err)) };
        }
    }

    window.pywebview = {
        api: {
            new_archive: () => call('new_archive_with_version', { version: 'PFF4' }),
            new_archive_with_version: (version) => call('new_archive_with_version', { version }),
            open_archive: () => call('open_archive'),
            show_open_dialog_for_import: () => call('show_open_dialog_for_import'),
            check_for_duplicates: (newFilesJson) => call('check_for_duplicates', { newFilesJson }),
            add_files: (newFilesJson, resolution) =>
                call('add_files_with_target_version', { newFilesJson, resolution, targetVersion: null }),
            add_files_with_target_version: (newFilesJson, resolution, targetVersion) =>
                call('add_files_with_target_version', { newFilesJson, resolution, targetVersion }),
            save_archive: () => call('save_archive'),
            save_archive_as: () => call('save_archive_as'),
            optimize_archive: () => call('optimize_archive_to', { targetVersion: null }),
            optimize_archive_to: (targetVersion) => call('optimize_archive_to', { targetVersion }),
            undo_last_operation: () => call('undo_last_operation'),
            delete_files: (fileMetadataJson) => call('delete_files', { fileMetadataJson }),
            rename_file: (metadataPos, newName) => call('rename_file', { metadataPos, newName }),
            export_files: (fileMetadataJson) => call('export_files', { fileMetadataJson }),
            show_detailed_user_guide: async () => {
                if (window.openDetailedGuide) {
                    window.openDetailedGuide();
                    return { success: true };
                }
                return { error: 'Guide trigger not found' };
            },
            quit: () => call('quit_app'),
        },
    };
})();