"""SQLite schema for HarmonyOS Notein content databases, version 27."""

SCHEMA = """
CREATE TABLE note_content (id TEXT PRIMARY KEY NOT NULL,page_id_list TEXT NOT NULL,saved_page_index INTEGER NOT NULL,zoom REAL NOT NULL);

CREATE TABLE stroke (id TEXT PRIMARY KEY NOT NULL,page_id TEXT NOT NULL,layer_id TEXT NOT NULL,creation_time INTEGER NOT NULL,record TEXT NOT NULL);

CREATE TABLE page (id TEXT PRIMARY KEY NOT NULL,note_id TEXT NOT NULL,paper_spec TEXT NOT NULL,paper_theme TEXT NOT NULL,creation_time INTEGER NOT NULL,last_modification_time INTEGER NOT NULL,tn_path TEXT NOT NULL);

CREATE TABLE TextBox (id TEXT PRIMARY KEY NOT NULL,pageId TEXT NOT NULL,text TEXT NOT NULL,boxWidth REAL NOT NULL,boxHeight REAL NOT NULL,bounds TEXT NOT NULL,lineHeight REAL NOT NULL,backgroundColor INTEGER NOT NULL,layerId TEXT NOT NULL,creationTime INTEGER NOT NULL);

CREATE TABLE Image (id TEXT PRIMARY KEY NOT NULL,pageId TEXT NOT NULL,url TEXT NOT NULL,bounds TEXT NOT NULL,rotation REAL NOT NULL,layerId TEXT NOT NULL,creationTime INTEGER NOT NULL);

CREATE TABLE NoteContentEntity (id TEXT NOT NULL,page_list TEXT,page_layer_list TEXT,outline_list TEXT NOT NULL,default_page_id TEXT NOT NULL,pdf_info_id TEXT,saved_page_index INTEGER NOT NULL,activated_page_layer_id TEXT NOT NULL,zoom REAL NOT NULL,unbounded_page_offset_x REAL NOT NULL,unbounded_page_offset_y REAL NOT NULL,unbounded_note INTEGER NOT NULL,creation_time INTEGER NOT NULL,last_modification_time INTEGER NOT NULL, page_offset_json TEXT NOT NULL DEFAULT '{"offset_x":0,"offset_y":0}',PRIMARY KEY(id));

CREATE TABLE PageEntity (id TEXT PRIMARY KEY NOT NULL,note_id TEXT NOT NULL,paper_spec TEXT,page_orientation TEXT NOT NULL,paper_theme TEXT,padding_color INTEGER NOT NULL,paper_padding TEXT,creation_time INTEGER NOT NULL,last_modification_time INTEGER NOT NULL,tn_path TEXT NOT NULL,unbounded INTEGER NOT NULL,source INTEGER NOT NULL,recover_note_id TEXT NOT NULL,recover_note_title TEXT NOT NULL,recover_index INTEGER NOT NULL,is_in_trash_bin INTEGER NOT NULL,history_page_id_list TEXT, rotation_direction_index INTEGER NOT NULL DEFAULT 0);

CREATE TABLE PdfInfoEntity (id TEXT PRIMARY KEY NOT NULL,pdf_path TEXT NOT NULL,tn_path TEXT NOT NULL,password TEXT);

CREATE TABLE TextBoxEntity (id TEXT PRIMARY KEY NOT NULL,page_id TEXT NOT NULL,text TEXT NOT NULL,text_size REAL NOT NULL,box_width REAL NOT NULL,box_height REAL NOT NULL,line_height REAL NOT NULL,background_color INTEGER NOT NULL,bounds TEXT,layer INTEGER NOT NULL,layer_id TEXT NOT NULL,default_text_color INTEGER NOT NULL,creation_time INTEGER NOT NULL,left REAL,top REAL,right REAL,bottom REAL, local_transform_json TEXT DEFAULT NULL);

CREATE TABLE ShapeEntity (id TEXT PRIMARY KEY NOT NULL,page_id TEXT NOT NULL,color INTEGER NOT NULL,width REAL NOT NULL,points TEXT NOT NULL,type INTEGER NOT NULL,blend_mode INTEGER NOT NULL,layer_id TEXT NOT NULL,tape_like INTEGER NOT NULL,style INTEGER NOT NULL,opacity_of_fill_color INTEGER NOT NULL,creation_time INTEGER NOT NULL,left REAL,top REAL,right REAL,bottom REAL, corner_radius REAL NOT NULL DEFAULT 0, selection_rotation REAL DEFAULT NULL);

CREATE TABLE DualLinkRefEntity (id TEXT NOT NULL,note_id TEXT NOT NULL,page_id TEXT NOT NULL,bounds TEXT NOT NULL,item_id TEXT,source_id TEXT,source_note_id TEXT,creation_time INTEGER NOT NULL,last_modification_time INTEGER NOT NULL,left REAL,top REAL,right REAL,bottom REAL,PRIMARY KEY(id));

CREATE TABLE `DualLinkSourceEntity` (`id` TEXT NOT NULL, `note_id` TEXT NOT NULL, `page_id` TEXT NOT NULL, `type` INTEGER NOT NULL, `bounds` TEXT NOT NULL, `text_bounds` TEXT NOT NULL, `ref_id` TEXT, `ref_note_id` TEXT, `creation_time` INTEGER NOT NULL, `last_modification_time` INTEGER NOT NULL, `left` REAL, `top` REAL, `right` REAL, `bottom` REAL, PRIMARY KEY(`id`));

CREATE TABLE `PageLayerEntity` (`id` TEXT NOT NULL, `note_id` TEXT NOT NULL, `visible` INTEGER NOT NULL, `extras` TEXT, `name` TEXT, `created_at` INTEGER NOT NULL DEFAULT 0, `modified_at` INTEGER NOT NULL DEFAULT 0, `deleted_at` INTEGER DEFAULT NULL, `purged_at` INTEGER DEFAULT NULL, `is_locked` INTEGER NOT NULL DEFAULT 0, `opacity` REAL NOT NULL DEFAULT 1.0, PRIMARY KEY(`id`));

CREATE TABLE StrokeEntity (id TEXT PRIMARY KEY NOT NULL,page_id TEXT NOT NULL,layer_id TEXT NOT NULL,creation_time INTEGER NOT NULL,record_json TEXT,left REAL,top REAL,right REAL,bottom REAL, ink_stroke_json TEXT DEFAULT NULL);

CREATE TABLE ImageEntity (id TEXT PRIMARY KEY NOT NULL,uri TEXT NOT NULL,layer INTEGER NOT NULL,layer_id TEXT NOT NULL,bounds TEXT,rotation REAL NOT NULL,page_id TEXT NOT NULL,creation_time INTEGER NOT NULL,last_modification_time INTEGER NOT NULL,left REAL,top REAL,right REAL,bottom REAL,fixed INTEGER NOT NULL);

CREATE TABLE QuoteTextAnnoEntity (id TEXT PRIMARY KEY NOT NULL,username TEXT NOT NULL,type INTEGER NOT NULL,text TEXT NOT NULL,creation_time INTEGER NOT NULL,last_modified_time INTEGER NOT NULL);

CREATE TABLE QuoteEntity (id TEXT PRIMARY KEY NOT NULL,page_id TEXT NOT NULL,type INTEGER NOT NULL,color INTEGER NOT NULL,bg_color INTEGER NOT NULL,underline_color INTEGER NOT NULL,label_rect TEXT NOT NULL,rect_list TEXT NOT NULL,text TEXT NOT NULL,anno_item_id_list TEXT,link_type INTEGER NOT NULL,link_id TEXT NOT NULL,layer_id TEXT NOT NULL,creation_time INTEGER NOT NULL, is_vertical_pdf_text INTEGER NOT NULL DEFAULT 0, is_rtl_or_btt_pdf_text INTEGER NOT NULL DEFAULT 0);

CREATE TABLE CommentEntity (id TEXT PRIMARY KEY NOT NULL,title TEXT NOT NULL,page_id TEXT NOT NULL,note_id TEXT NOT NULL,quote_id TEXT,creation_time INTEGER NOT NULL,last_modification_time INTEGER NOT NULL,sort_key INTEGER);

CREATE TABLE OutlineEntity (id TEXT PRIMARY KEY NOT NULL,title TEXT NOT NULL,parent_id TEXT,page_id TEXT NOT NULL,note_id TEXT NOT NULL,quote_id TEXT,children TEXT NOT NULL,creation_time INTEGER NOT NULL,last_modification_time INTEGER NOT NULL);

CREATE TABLE HyperLinkEntity (id TEXT PRIMARY KEY NOT NULL,bounds TEXT,page_id TEXT NOT NULL,type INTEGER NOT NULL,destination TEXT NOT NULL,extras TEXT,creation_time INTEGER NOT NULL,last_modification_time INTEGER NOT NULL,left REAL,top REAL,right REAL,bottom REAL);

CREATE TABLE `AudioFileEntity` (`id` TEXT NOT NULL, `file_path` TEXT NOT NULL, `audio_name` TEXT NOT NULL, `duration` INTEGER NOT NULL, `play_speed` REAL NOT NULL, `creation_time` INTEGER NOT NULL, `last_modification_time` INTEGER NOT NULL, PRIMARY KEY(`id`));

CREATE TABLE `AudioSyncRecordEntity` (`id` TEXT NOT NULL, `audio_id` TEXT NOT NULL, `audio_position` INTEGER NOT NULL, `display_item_id` TEXT NOT NULL, `display_item_type` INTEGER NOT NULL, `creation_time` INTEGER NOT NULL, `last_modification_time` INTEGER NOT NULL, `deleted` INTEGER NOT NULL, PRIMARY KEY(`id`));

CREATE TABLE `NoteAudioFileIdsFieldEntity` (`id` TEXT NOT NULL, `note_id` TEXT NOT NULL, `audio_file_ids` TEXT NOT NULL, PRIMARY KEY(`id`));

CREATE TABLE PdfMarkupEntity (id TEXT PRIMARY KEY,page_id TEXT NOT NULL,text TEXT NOT NULL DEFAULT '',char_start INTEGER NOT NULL DEFAULT 0,char_count INTEGER NOT NULL DEFAULT 0,line_rects TEXT NOT NULL DEFAULT '[]',markup_type INTEGER NOT NULL DEFAULT 1,color INTEGER NOT NULL DEFAULT 0,creation_time INTEGER NOT NULL DEFAULT 0,last_modification_time INTEGER NOT NULL DEFAULT 0);

CREATE INDEX idx_pdf_markup_page ON PdfMarkupEntity(page_id);

CREATE TABLE PageTextCache (id INTEGER PRIMARY KEY AUTOINCREMENT,page_id TEXT NOT NULL,source_type INTEGER NOT NULL,source_id TEXT,plain_text TEXT NOT NULL,extract_version INTEGER NOT NULL);

CREATE INDEX idx_page_text_cache_page ON PageTextCache(page_id);

CREATE TABLE annotation_blocks (
      id TEXT PRIMARY KEY NOT NULL, page_id TEXT NOT NULL,
      text TEXT NOT NULL, rect_list_json TEXT NOT NULL, char_ranges_json TEXT NOT NULL,
      markup_type INTEGER NOT NULL CHECK(markup_type BETWEEN 1 AND 3), color INTEGER NOT NULL,
      comment TEXT, caption TEXT, sort_order TEXT NOT NULL,
      created_at INTEGER NOT NULL, modified_at INTEGER NOT NULL, deleted_at INTEGER,
      bounds_json TEXT NOT NULL);

CREATE INDEX annotation_blocks_page_active ON annotation_blocks(page_id,deleted_at,sort_order);

CREATE TABLE InkPageVersion(page_id TEXT PRIMARY KEY, ink_version INTEGER NOT NULL);

CREATE TABLE InkPageIndex(
      page_id TEXT PRIMARY KEY, ink_version INTEGER NOT NULL, semantic_version TEXT NOT NULL,
      det_backend TEXT NOT NULL, rec_backend TEXT NOT NULL);

CREATE TABLE InkLineIndex(
      page_id TEXT NOT NULL, line_index INTEGER NOT NULL, text TEXT NOT NULL,
      left REAL NOT NULL, top REAL NOT NULL, right REAL NOT NULL, bottom REAL NOT NULL,
      PRIMARY KEY(page_id,line_index));

CREATE TRIGGER ink_stroke_insert AFTER INSERT ON StrokeEntity BEGIN
      INSERT INTO InkPageVersion(page_id,ink_version) VALUES(NEW.page_id,1)
      ON CONFLICT(page_id) DO UPDATE SET ink_version=ink_version+1;
    END;

CREATE TRIGGER ink_stroke_update AFTER UPDATE ON StrokeEntity BEGIN
      INSERT INTO InkPageVersion(page_id,ink_version) VALUES(OLD.page_id,1)
      ON CONFLICT(page_id) DO UPDATE SET ink_version=ink_version+1;
      INSERT INTO InkPageVersion(page_id,ink_version) SELECT NEW.page_id,1 WHERE NEW.page_id<>OLD.page_id
      ON CONFLICT(page_id) DO UPDATE SET ink_version=ink_version+1;
    END;

CREATE TRIGGER ink_stroke_delete AFTER DELETE ON StrokeEntity BEGIN
      INSERT INTO InkPageVersion(page_id,ink_version) VALUES(OLD.page_id,1)
      ON CONFLICT(page_id) DO UPDATE SET ink_version=ink_version+1;
    END;

CREATE TRIGGER ink_page_geometry_update
    AFTER UPDATE OF paper_spec,unbounded,is_in_trash_bin ON PageEntity BEGIN
      INSERT INTO InkPageVersion(page_id,ink_version) VALUES(NEW.id,1)
      ON CONFLICT(page_id) DO UPDATE SET ink_version=ink_version+1;
    END;

CREATE TRIGGER ink_page_delete AFTER DELETE ON PageEntity BEGIN
      DELETE FROM InkLineIndex WHERE page_id=OLD.id;
      DELETE FROM InkPageIndex WHERE page_id=OLD.id;
      DELETE FROM InkPageVersion WHERE page_id=OLD.id;
    END;

CREATE TABLE InkBackfillFailure(page_id TEXT PRIMARY KEY,ink_version INTEGER NOT NULL,semantic_version TEXT NOT NULL,status TEXT NOT NULL,attempts INTEGER NOT NULL,error TEXT NOT NULL);

CREATE TRIGGER ink_backfill_page_delete AFTER DELETE ON PageEntity BEGIN DELETE FROM InkBackfillFailure WHERE page_id=OLD.id; END;

PRAGMA user_version = 27;
"""
