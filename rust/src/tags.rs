//! Comment holds the vibe. Grouping and Comment 2 hold the rhythm.
//! Artwork, title, artist, BPM, and key stay on the tag that was already there.

use std::path::Path;

use lofty::config::WriteOptions;
use lofty::file::{AudioFile, TaggedFileExt};
use lofty::probe::Probe;
use lofty::tag::{ItemKey, ItemValue, Tag, TagItem, TagType};

pub fn read_labels(path: &Path) -> (String, String) {
    let Ok(probed) = Probe::open(path) else {
        return (String::new(), String::new());
    };
    let Ok(tagged) = probed.read() else {
        return (String::new(), String::new());
    };
    let Some(tag) = tagged.primary_tag().or_else(|| tagged.first_tag()) else {
        return (String::new(), String::new());
    };
    let vibe = tag
        .get_string(&ItemKey::Comment)
        .map(str::trim)
        .unwrap_or("")
        .to_string();
    let grouping = tag
        .get_string(&ItemKey::ContentGroup)
        .map(str::trim)
        .filter(|text| !text.is_empty())
        .map(str::to_string)
        .or_else(|| custom_text(tag, "COMMENT2"))
        .or_else(|| custom_text(tag, "Comment 2"))
        .unwrap_or_default();
    (vibe, grouping)
}

pub fn write_labels(path: &Path, vibe: &str, rhythm: &str) -> Result<(), String> {
    let mut tagged = Probe::open(path)
        .and_then(|probe| probe.read())
        .map_err(|err| format!("{}: {err}", path.display()))?;
    if tagged.primary_tag().is_none() {
        let kind = tag_type_for(path);
        tagged.insert_tag(Tag::new(kind));
    }
    {
        let tag = tagged
            .primary_tag_mut()
            .ok_or_else(|| format!("No tag on {}", path.display()))?;
        tag.insert_text(ItemKey::Comment, vibe.to_string());
        tag.insert_text(ItemKey::ContentGroup, rhythm.to_string());
        insert_custom(tag, "COMMENT2", rhythm);
        insert_custom(tag, "Comment 2", rhythm);
    }
    let options = WriteOptions::new().use_id3v23(true);
    tagged
        .save_to_path(path, options)
        .map_err(|err| format!("{}: {err}", path.display()))
}

fn tag_type_for(path: &Path) -> TagType {
    match path.extension().and_then(|ext| ext.to_str()).unwrap_or("").to_ascii_lowercase().as_str() {
        "flac" => TagType::VorbisComments,
        "m4a" | "mp4" | "aac" => TagType::Mp4Ilst,
        _ => TagType::Id3v2,
    }
}

fn custom_text(tag: &Tag, description: &str) -> Option<String> {
    for item in tag.items() {
        let key = item.key();
        let matches = match key {
            ItemKey::Unknown(name) => name.eq_ignore_ascii_case(description),
            _ => false,
        };
        if matches {
            if let Some(text) = item.value().text() {
                let trimmed = text.trim();
                if !trimmed.is_empty() {
                    return Some(trimmed.to_string());
                }
            }
        }
    }
    None
}

fn insert_custom(tag: &mut Tag, description: &str, value: &str) {
    tag.remove_key(&ItemKey::Unknown(description.to_string()));
    tag.insert(TagItem::new(
        ItemKey::Unknown(description.to_string()),
        ItemValue::Text(value.to_string()),
    ));
}
