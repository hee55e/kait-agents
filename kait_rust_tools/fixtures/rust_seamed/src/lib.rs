pub struct Payload {
    pub id: usize,
    pub label: &'static str,
}

// seam-note-01
// seam-note-02
// seam-note-03
// seam-note-04
// seam-note-05
// seam-note-06
// seam-note-07
// seam-note-08
// seam-note-09
// seam-note-10
// seam-note-11
// seam-note-12
// seam-note-13
// seam-note-14
// seam-note-15
// seam-note-16
// seam-note-17
// seam-note-18
// seam-note-19
// seam-note-20
// seam-note-21
// seam-note-22
// seam-note-23
// seam-note-24
// seam-note-25
// seam-note-26
// seam-note-27
// seam-note-28
// seam-note-29
// seam-note-30
// seam-note-31
// seam-note-32
// seam-note-33
// seam-note-34
// seam-note-35
// seam-note-36
// seam-note-37
// seam-note-38
// seam-note-39
// seam-note-40
// seam-note-41
// seam-note-42
// seam-note-43
// seam-note-44
// seam-note-45
// seam-note-46
// seam-note-47
// seam-note-48
// seam-note-49
// seam-note-50
// seam-note-51
// seam-note-52
// seam-note-53
// seam-note-54
// seam-note-55
// seam-note-56
// seam-note-57
// seam-note-58
// seam-note-59
// seam-note-60
// seam-note-61
// seam-note-62
// seam-note-63
// seam-note-64
// seam-note-65
// seam-note-66
// seam-note-67
// seam-note-68
// seam-note-69
// seam-note-70
// seam-note-71
// seam-note-72
// seam-note-73
// seam-note-74
// seam-note-75
// seam-note-76
// seam-note-77
// seam-note-78
// seam-note-79
// seam-note-80

pub fn build_payload(id: usize) -> Payload {
    Payload { id, label: "payload" }
}

pub fn normalize_payload(payload: Payload) -> Payload {
    Payload {
        id: payload.id + 1,
        label: payload.label,
    }
}
