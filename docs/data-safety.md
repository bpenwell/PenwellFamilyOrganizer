# Keeping a family's drive safe

The app must never be the reason a file is lost. A drive can hold a million files, most of them not photos, with thirty years of
meaning in its folder names. These are the promises, where they are kept, and the test that fails when one is broken
(`tests/test_drive_safety.py` unless another file is named).

| Promise | How | Test |
| --- | --- | --- |
| Looking changes nothing | The scan and every preview only read; plans go to `_PhotoLibrary/plans` | `test_looking_changes_nothing` |
| A drive without a second copy is never changed without a question | `copycheck.guard`, on the server: sorting, saving dates in files, archiving or deleting a whole tab of Duplicates, and emptying the old Deleted folder ask first, unless a copy that was read back whole holds those photos. Older photos the app would move by itself wait (`copycheck.hold`). When another drive looks like a copy nobody checked (`relatives.py`), or a check found files missing, going on takes a ticked box, or the DELETE typed for the delete itself. Photos somebody selected by hand go without this question; the page says when it is the last copy on the drive. An older version of the app doesn't know this rule | `tests/test_copycheck.py`, `tests/test_relatives.py` |
| A second copy is only called complete when every file was read | `secondcheck.Check` reads every file on both drives from start to end. Missing, different, unreadable or changed on the way: it hasn't passed. It writes nothing on the copy, unless asked to add the missing files, and then never over a file | `tests/test_secondcheck.py` |
| Nothing is lost by a sort | `take_census` lists every file on the drive before the first move, `check_census` looks for each one after the last. Without that list there is no sort | `test_a_sort_loses_nothing_and_undo_restores_every_byte`, `test_no_list_of_the_drive_no_sort`, `test_a_file_that_vanishes_during_a_sort_is_reported` |
| No file is overwritten | Every rename goes through `safety.move_new` | `test_a_move_never_replaces_a_file` |
| Every sort can be undone | One line per move in `plans/undo-reorganize-<run>.jsonl`, on the drive itself before the move. It is enough on its own: without the plan, and with a new catalog | `test_undo_works_without_the_plan_and_with_a_line_cut_short`, `test_undo_works_with_a_library_made_anew` |
| The power may go at any moment | Journal first, then the move, then the catalog; each side can be worked out from the others | the `*_cut_off_at_any_step_*` tests stop a sort, an undo, archiving and date writes before and after every single step |
| A crop or a turn can always be undone | What is about to happen is on the drive first (`plans/undo-crop-….json`, `"state": "started"`), then the picture changes. `crop.finish_changes` finishes or drops one that was cut off when the library opens | `test_a_crop_or_turn_cut_off_at_any_step_can_be_undone` |
| Nothing is lost by an undo | The same list of every file, made before an undo and checked after it | `test_a_file_that_vanishes_during_an_undo_is_reported` |
| Backups are real | `copy_checked` reads the backup back before the original changes; a date is written into a copy that has to hold the same picture | `test_a_bad_backup_stops_the_change` |
| The last copy never goes unsaid | `dupes.last_copies` counts pictures that would have no copy left; the page says so before the delete, with a tick for a whole page or more than 20 photos, and `POST /api/delete` refuses without `last_ok` | `tests/test_last_copy.py` |
| A damaged or lost library file never means starting from nothing | `rescue.py` reads what is left (also from `FOUND.000` and spare copies), sets the damaged file aside, and touches no photo | `test_a_damaged_catalog_is_repaired_and_only_the_lost_photos_are_read_again` |
| A copy is deleted only when it is one | `dupes.delete_problem` compares every byte of files said to be the same, and keeps a Live Photo's only clip | `test_a_copy_damaged_in_the_middle_never_costs_the_good_one`, `test_a_live_photos_only_clip_is_not_deleted_with_a_copy` |
| Clearing a whole tab of Duplicates keeps one photo of every set | `POST /api/duplicates/all` wants a second yes (DELETE typed for deleting for good). `dupes.still_so` checks each set against the list as it is then, and the kept photo has to be there, outside the Archive, before its copies go | `tests/test_dupes_all.py`, `tests/test_ui_dupes_all.py` |
| A DVD goes whole or not at all | `discs.take_out` reads both DVDs from start to end, menus too, and takes the extra one out only when every byte is the same. Its folder is renamed into the Archive in one step, with each video written down first; deleting for good happens from there | `tests/test_discs.py` |
| Only photos in the library's folders are changed | `labels.outside` is asked before every move, delete, archive, date write, crop and hide. Unticked photos leave first thing in a scan (`labels.clear_out`), so stopping it doesn't matter | `tests/test_outside.py` |
| What was in a folder before a sort isn't taken in | Sorting into a folder that isn't ticked asks first, then notes each file that was there (`labels.open_for_sorting`, table `kept_out`) and scans walk past them | `tests/test_outside.py` |
| Links to other folders aren't followed | The scan stops at symbolic links and Windows junctions (`safety.is_folder`) | `tests/test_outside.py` |
| Work stays in one piece | See below | `test_photos_that_belong_to_work_stay_with_it`, `test_what_belongs_to_work`, `test_a_folder_full_of_documents_is_never_touched_until_somebody_says_so` |
| The first folder is never forgotten | `lineage.origins` keeps the whole first path, `foldernames` makes tags of it, and the first census stays on the drive as a list of its own | `test_the_first_folder_is_never_forgotten` |
| Hidden photos stay hidden | `safety.forget` takes them out of the lists, plans and undo files | `test_a_hidden_photo_leaves_the_lists_and_undo_files` |
| Another drive's names never replace yours | `merge.py` only fills gaps and guesses, reads the other drive through a copy, and saves each change together with the row that undoes it | `tests/test_merge_faces.py` |

`tests/file_changes_allowed.json` counts every call in the app that removes, replaces or moves a file. A new one fails the build until somebody
has looked at it.

## What is never moved

1. **Sets a program reads as one thing**, whatever the options say: Apple photo libraries, phone backups, DVD folders, saved web pages, apps
   (`safety.in_set`). Phone backups, discs and programs also keep every file when copies are deleted or archived (`safety.breaks`), unless a whole DVD is here twice (`discs.py`). An Apple photo
   library or a saved page only misses the one picture, so an extra copy may go from there.
2. **Folders that are never touched**: the ones ticked in Sort photos (Manage), folders of your own (Your folders) and photos moved somewhere by hand, and by themselves top folders with 100 documents or more
   (`reorganize.never_move`). Automatic sorting keeps to them, and copies in them are never ticked for removal.
3. **Photos beside documents, web pages, CAD files or programs** (`safety.WorkFolders`), unless "Leave work and project folders alone" is off.
4. Documents themselves. The app only moves photos, videos and the files that go with them.

## Before a big sort on somebody else's drive

1. A second full copy on **another** drive, made and checked (every file read back), then unplugged. The undo helps against mistakes, not against
   a drive that breaks.
2. Leave the original drive alone. Work on the copy.
3. Try one folder: sort, look, undo, look again. Then the rest.

## Known gaps

* The check after a sort compares places and sizes, not contents. A rename doesn't rewrite contents.
* Links from other programs (Lightroom catalogs, shortcuts, media linked in a presentation) aren't followed: put such folders on the never-touched list.
