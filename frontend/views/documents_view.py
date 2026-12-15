from __future__ import annotations

import time

import streamlit as st

from frontend.api_client import ApiClient, ApiError
from frontend.bulk_import import parse_acl_map
from frontend.config import config
from frontend.state import RoleFlags
from frontend.styles import clearance_badge_html, render_page_header, status_badge_html


def render_documents_view(client: ApiClient, flags: RoleFlags) -> None:
    """Render document list, status polling, download, and admin upload/folders/ACL controls."""
    if flags.is_superadmin:
        st.warning("Superadmin cannot access tenant documents directly.")
        return

    render_page_header(
        "Documents",
        "Upload, organize, inspect ingestion status, and manage document permissions.",
    )

    try:
        folders_resp = client.list_folders(limit=100)
        folders = folders_resp.get("folders", [])
    except ApiError as exc:
        st.error(f"Failed to load folders ({exc.status_code}): {exc.detail}")
        folders = []

    folder_map = {f["id"]: f"{f['name']} (L{f.get('sensitivity', 0)})" for f in folders}

    groups: list[dict] = []
    members: list[dict] = []
    if flags.is_tenant_admin:
        try:
            groups = client.list_groups(limit=100).get("groups", [])
        except ApiError:
            groups = []
        try:
            members = client.list_members(limit=100).get("members", [])
        except ApiError:
            members = []

    if flags.is_tenant_admin:
        with st.expander("Upload Document", expanded=False):
            _render_upload_section(client, folders, folder_map, groups)
        with st.expander("Bulk Import (ZIP + documents_acl_map.json)", expanded=False):
            _render_bulk_import_section(client, folders)
        with st.expander("Manage Folders", expanded=False):
            _render_folder_management(client, folders, folder_map)

    st.subheader("Document Library")
    f1, f2, f3 = st.columns([2, 1, 1])
    folder_options = ["all"] + [f["id"] for f in folders]
    selected_folder = f1.selectbox(
        "Folder",
        options=folder_options,
        format_func=lambda fid: "All Folders" if fid == "all" else folder_map.get(fid, fid),
        key="doc_filter_folder",
    )
    selected_status = f2.selectbox(
        "Status",
        options=["all", "ready", "pending", "processing", "failed"],
        key="doc_filter_status",
    )
    if f3.button("Refresh List", width="stretch"):
        st.rerun()

    page_size = 20
    page_num = int(st.session_state.get("doc_page", 0))
    try:
        docs_resp = client.list_documents(
            skip=page_num * page_size,
            limit=page_size,
            folder_id=None if selected_folder == "all" else selected_folder,
            status=selected_status,
        )
    except ApiError as exc:
        st.error(f"Could not list documents ({exc.status_code}): {exc.detail}")
        return

    documents = docs_resp.get("documents", [])
    total = docs_resp.get("total", 0)
    st.caption(f"Showing {len(documents)} of {total} authorized document(s)")

    p1, p2, _ = st.columns([1, 1, 4])
    if p1.button("Previous", disabled=page_num <= 0):
        st.session_state["doc_page"] = max(0, page_num - 1)
        st.rerun()
    if p2.button("Next", disabled=(page_num + 1) * page_size >= total):
        st.session_state["doc_page"] = page_num + 1
        st.rerun()

    if not documents:
        st.info("No authorized documents match the current filters.")
        return

    if flags.is_tenant_admin:
        _render_bulk_delete_controls(
            client=client,
            documents=documents,
            total=total,
            folder_map=folder_map,
            selected_folder=selected_folder,
            selected_status=selected_status,
        )

    for doc in documents:
        doc_id = doc["id"]
        label = (
            f"{doc['title']} (`{doc['filename']}`) — "
            f"Status: **{doc['status']}** | Sensitivity: **L{doc['sensitivity']}**"
        )
        with st.expander(label, expanded=False):
            st.markdown(
                f'<div class="rag-meta-strip">'
                f"{status_badge_html(doc.get('status'))}"
                f"{clearance_badge_html(doc.get('sensitivity', 0))}"
                f"</div>",
                unsafe_allow_html=True,
            )
            c1, c2, c3 = st.columns(3)
            c1.write(f"**MIME:** `{doc['mime_type']}`")
            c2.write(f"**Size:** {doc['size_bytes']} bytes")
            c3.write(f"**Folder:** {folder_map.get(doc.get('folder_id'), 'Root')}")

            b1, b2 = st.columns(2)
            if b1.button("Check Ingestion Status", key=f"status_{doc_id}"):
                try:
                    status_data = client.get_document_status(doc_id)
                    st.json(status_data)
                except ApiError as exc:
                    st.error(f"Status check failed ({exc.status_code}): {exc.detail}")

            if b2.button("Prepare Download", key=f"prep_dl_{doc_id}"):
                try:
                    content, dl_name = client.download_document(doc_id)
                    st.session_state[f"dl_payload_{doc_id}"] = (content, dl_name)
                except ApiError as exc:
                    st.error(f"Download failed ({exc.status_code}): {exc.detail}")

            dl_payload = st.session_state.get(f"dl_payload_{doc_id}")
            if dl_payload:
                content, dl_name = dl_payload
                st.download_button(
                    label=f"Save {dl_name}",
                    data=content,
                    file_name=dl_name,
                    mime=doc.get("mime_type") or "application/octet-stream",
                    key=f"save_dl_{doc_id}",
                )

            if flags.is_tenant_admin:
                st.divider()
                _render_admin_doc_controls(client, doc, folders, folder_map, groups, members)


def _render_bulk_delete_controls(
    client: ApiClient,
    documents: list[dict],
    total: int,
    folder_map: dict[str, str],
    selected_folder: str,
    selected_status: str,
) -> None:
    doc_labels = {
        d["id"]: f"{d['title']} ({d['filename']}) — {folder_map.get(d.get('folder_id'), 'Root')}"
        for d in documents
    }
    with st.expander("Bulk Delete Documents", expanded=False):
        select_all_page = st.checkbox(
            f"Select all on this page ({len(documents)})",
            key="bulk_del_select_page",
        )
        if select_all_page:
            target_ids = [d["id"] for d in documents]
        else:
            target_ids = st.multiselect(
                "Select documents to delete",
                options=[d["id"] for d in documents],
                format_func=lambda did: doc_labels.get(did, did),
                key="bulk_del_multiselect",
            )

        c1, c2 = st.columns(2)
        if c1.button(
            f"Delete Selected ({len(target_ids)})",
            type="primary",
            disabled=not target_ids,
            key="bulk_del_selected_btn",
        ):
            deleted = 0
            errors: list[str] = []
            with client.pooled():
                for did in target_ids:
                    try:
                        client.delete_document(did)
                        deleted += 1
                    except ApiError as exc:
                        errors.append(f"{doc_labels.get(did, did)}: {exc.detail}")
            if errors:
                st.warning(
                    f"Deleted {deleted} document(s); {len(errors)} failed: "
                    f"{'; '.join(errors[:5])}"
                )
            else:
                st.success(f"Deleted {deleted} document(s).")
            st.rerun()

        confirm_all = c2.checkbox(
            f"Confirm delete ALL ({total}) matching filter",
            key="bulk_del_confirm_all",
        )
        if c2.button(
            f"Delete All ({total})",
            disabled=not confirm_all,
            key="bulk_del_all_btn",
        ):
            all_ids: list[str] = []
            skip = 0
            page_limit = 100
            try:
                with client.pooled():
                    while True:
                        resp = client.list_documents(
                            skip=skip,
                            limit=page_limit,
                            folder_id=None if selected_folder == "all" else selected_folder,
                            status=selected_status,
                        )
                        batch = resp.get("documents", [])
                        if not batch:
                            break
                        all_ids.extend(d["id"] for d in batch)
                        if len(batch) < page_limit:
                            break
                        skip += page_limit

                    deleted = 0
                    errors = []
                    for did in all_ids:
                        try:
                            client.delete_document(did)
                            deleted += 1
                        except ApiError as exc:
                            errors.append(f"{did}: {exc.detail}")
            except ApiError as exc:
                st.error(f"Could not list documents ({exc.status_code}): {exc.detail}")
                return

            if errors:
                st.warning(
                    f"Deleted {deleted} document(s); {len(errors)} failed: "
                    f"{'; '.join(errors[:5])}"
                )
            else:
                st.success(f"Deleted {deleted} document(s).")
            st.session_state["doc_page"] = 0
            st.rerun()


def _render_upload_section(
    client: ApiClient,
    folders: list[dict],
    folder_map: dict[str, str],
    groups: list[dict],
) -> None:
    folder_choices = [None] + [f["id"] for f in folders]
    target_folder = st.selectbox(
        "Target Folder (optional)",
        options=folder_choices,
        format_func=lambda fid: "Root (No Folder)" if fid is None else folder_map.get(fid, fid),
        key="upload_folder_select",
    )
    group_map = {g["id"]: g["name"] for g in groups}
    allowed_depts = st.multiselect(
        "Allowed Departments (ACL)",
        options=[g["id"] for g in groups],
        format_func=lambda gid: group_map.get(gid, gid),
        help=(
            "Members in selected departments (with sufficient clearance) "
            "will be able to access this document."
        ),
        key="upload_allowed_depts",
    )
    auto_match_dept = st.checkbox(
        "Auto-allow department matching selected folder name",
        value=True,
        key="upload_auto_match_dept",
    )
    uploaded = st.file_uploader(
        "Choose file",
        type=list(config.allowed_upload_types),
        key="doc_uploader",
    )
    if st.button("Upload", type="primary", disabled=uploaded is None, key="upload_submit_btn"):
        if uploaded is None:
            return
        raw_bytes = uploaded.getvalue()
        if len(raw_bytes) > config.max_upload_bytes:
            st.error(f"File exceeds maximum allowed size ({config.max_upload_bytes} bytes).")
            return
        try:
            created = client.upload_document(
                file_bytes=raw_bytes,
                filename=uploaded.name,
                mime_type=uploaded.type or "application/octet-stream",
                folder_id=target_folder,
            )
        except ApiError as exc:
            st.error(f"Upload failed ({exc.status_code}): {exc.detail}")
            return

        target_group_ids = list(dict.fromkeys(allowed_depts))
        if auto_match_dept and target_folder:
            folder_obj = next((f for f in folders if f["id"] == target_folder), None)
            if folder_obj:
                fname_lower = folder_obj["name"].strip().lower()
                for g in groups:
                    if g["name"].strip().lower() == fname_lower and g["id"] not in target_group_ids:
                        target_group_ids.append(g["id"])

        acl_ok = 0
        acl_errors: list[str] = []
        for gid in target_group_ids:
            try:
                client.upsert_document_acl(created["id"], "group", gid, "allow")
                acl_ok += 1
            except ApiError as exc:
                acl_errors.append(f"{group_map.get(gid, gid)}: {exc.detail}")

        if acl_errors:
            st.warning(
                f"Uploaded `{created['filename']}`, but some ACLs failed: {'; '.join(acl_errors)}"
            )
        else:
            acl_note = f", allowed departments: {acl_ok}" if acl_ok else ""
            st.toast(f"Uploaded {created['filename']}{acl_note}.")
            st.success(
                f"Uploaded `{created['filename']}` (status: `{created['status']}`{acl_note})."
            )
        st.rerun()


def _render_bulk_import_section(client: ApiClient, folders: list[dict]) -> None:
    st.caption(
        "Upload a `.zip` of your root folder (containing department subfolders) together with "
        "`documents_acl_map.json`. Departments, folders, sensitivities, and access rules are "
        "configured automatically (Level 0 shared across departments; Level 1–3 department-only)."
    )
    zip_file = st.file_uploader("Root Folder (.zip)", type=["zip"], key="bulk_zip_uploader")
    acl_json = st.file_uploader(
        "documents_acl_map.json",
        type=["json"],
        key="bulk_acl_json_uploader",
    )

    if st.button(
        "Upload & Unzip Dataset",
        type="primary",
        disabled=zip_file is None or acl_json is None,
        key="two_stage_upload_btn",
    ):
        if zip_file is None or acl_json is None:
            return
        try:
            parse_acl_map(acl_json.getvalue())
        except Exception as exc:
            st.error(f"Invalid acl_map.json: {exc}")
            return

        with st.spinner("Uploading and unzipping dataset to storage..."):
            try:
                res = client.upload_dataset_zip(
                    zip_bytes=zip_file.getvalue(),
                    zip_name=zip_file.name,
                    acl_bytes=acl_json.getvalue(),
                    acl_name=acl_json.name,
                )
                st.session_state["active_dataset_batch_id"] = res["batch_id"]
                st.success("Upload and unzip complete! Click 'Start Ingestion' below to begin.")
            except ApiError as exc:
                st.error(f"Dataset upload failed: {exc}")

    active_batch_id = st.session_state.get("active_dataset_batch_id")
    if active_batch_id:
        try:
            bstat = client.get_batch_status(active_batch_id)
        except ApiError:
            bstat = {"status": "uploaded", "percent": 0}

        batch_status = bstat.get("status", "uploaded")
        pct = int(bstat.get("percent", 0))

        if batch_status == "uploaded":
            if st.button("Start Ingestion", type="primary", key="two_stage_run_btn"):
                try:
                    client.run_ingestion_batch(active_batch_id)
                    st.rerun()
                except ApiError as exc:
                    st.error(f"Failed to start ingestion: {exc}")
        elif batch_status in ("queued", "processing"):
            st.progress(pct / 100.0, text=f"Embedding Progress: {pct}%")
            time.sleep(2)
            st.rerun()
        elif batch_status in ("completed", "completed_with_errors"):
            st.progress(1.0, text="Embedding Progress: 100%")
            st.success("Ingestion complete (100%). Email notification sent.")


def _render_folder_management(
    client: ApiClient,
    folders: list[dict],
    folder_map: dict[str, str],
) -> None:
    with st.form("create_folder_form"):
        name = st.text_input("New Folder Name")
        sensitivity = st.selectbox("Sensitivity Level", options=[0, 1, 2, 3], index=0)
        parent_choices = [None] + [f["id"] for f in folders]
        parent_id = st.selectbox(
            "Parent Folder",
            options=parent_choices,
            format_func=lambda fid: "None (Root)" if fid is None else folder_map.get(fid, fid),
        )
        submitted = st.form_submit_button("Create Folder")
    if submitted and name.strip():
        try:
            client.create_folder(name.strip(), parent_id=parent_id, sensitivity=int(sensitivity))
            st.success("Folder created.")
            st.rerun()
        except ApiError as exc:
            st.error(f"Create folder failed ({exc.status_code}): {exc.detail}")

    if folders:
        del_id = st.selectbox(
            "Delete Folder",
            options=[f["id"] for f in folders],
            format_func=lambda fid: folder_map.get(fid, fid),
            key="delete_folder_select",
        )
        if st.button("Delete Selected Folder", key="delete_folder_btn"):
            try:
                client.delete_folder(del_id)
                st.success("Folder deleted.")
                st.rerun()
            except ApiError as exc:
                st.error(f"Delete folder failed ({exc.status_code}): {exc.detail}")


def _format_member_option(member: dict) -> str:
    name = (member.get("full_name") or "").strip()
    email = (member.get("email") or "").strip()
    if name and email:
        return f"{name} ({email})"
    return email or name or member.get("user_id", "")


def _render_admin_doc_controls(
    client: ApiClient,
    doc: dict,
    folders: list[dict],
    folder_map: dict[str, str],
    groups: list[dict],
    members: list[dict],
) -> None:
    doc_id = doc["id"]
    with st.form(f"edit_doc_{doc_id}"):
        new_title = st.text_input("Title", value=doc["title"])
        new_sensitivity = st.selectbox(
            "Sensitivity",
            options=[0, 1, 2, 3],
            index=int(doc.get("sensitivity", 0)),
        )
        folder_choices = [None] + [f["id"] for f in folders]
        cur_folder = doc.get("folder_id")
        cur_idx = folder_choices.index(cur_folder) if cur_folder in folder_choices else 0
        new_folder = st.selectbox(
            "Folder",
            options=folder_choices,
            index=cur_idx,
            format_func=lambda fid: "Root" if fid is None else folder_map.get(fid, fid),
        )
        save_btn = st.form_submit_button("Save Metadata")
    if save_btn:
        try:
            client.update_document(
                doc_id,
                title=new_title.strip(),
                folder_id=new_folder or "",
                sensitivity=int(new_sensitivity),
            )
            st.success("Document updated.")
            st.rerun()
        except ApiError as exc:
            st.error(f"Update failed ({exc.status_code}): {exc.detail}")

    a1, a2 = st.columns(2)
    if a1.button("Reprocess Ingestion", key=f"reprocess_{doc_id}"):
        try:
            client.reprocess_document(doc_id)
            st.success("Reprocess queued.")
            st.rerun()
        except ApiError as exc:
            st.error(f"Reprocess failed ({exc.status_code}): {exc.detail}")

    if a2.button("Delete Document", key=f"delete_{doc_id}"):
        try:
            client.delete_document(doc_id)
            st.success("Document deleted.")
            st.rerun()
        except ApiError as exc:
            st.error(f"Delete failed ({exc.status_code}): {exc.detail}")

    st.markdown("**Document ACLs**")
    try:
        acl_resp = client.list_document_acl(doc_id)
        entries = acl_resp.get("acl_entries", [])
        if entries:
            st.dataframe(entries, width="stretch", hide_index=True)
        else:
            st.caption("No explicit ACL entries (default-deny applies to non-admin members).")
    except ApiError as exc:
        st.error(f"Could not load ACLs ({exc.status_code}): {exc.detail}")

    group_map = {g["id"]: g["name"] for g in groups}
    member_map = {m["user_id"]: _format_member_option(m) for m in members}

    p_type_label = st.selectbox(
        "Principal Type",
        options=["department", "user"],
        key=f"acl_ptype_{doc_id}",
    )
    p_type = "group" if p_type_label == "department" else "user"

    if p_type == "group" and groups:
        p_id = st.selectbox(
            "Department",
            options=[g["id"] for g in groups],
            format_func=lambda gid: group_map.get(gid, gid),
            key=f"acl_dept_{doc_id}",
        )
    elif p_type == "user" and members:
        p_id = st.selectbox(
            "Member",
            options=[m["user_id"] for m in members],
            format_func=lambda uid: member_map.get(uid, uid),
            key=f"acl_user_{doc_id}",
        )
    else:
        p_id = st.text_input("Principal UUID", key=f"acl_uuid_{doc_id}")

    perm = st.selectbox("Permission", options=["allow", "deny"], key=f"acl_perm_{doc_id}")
    if st.button("Upsert ACL Entry", key=f"acl_submit_{doc_id}") and str(p_id).strip():
        try:
            client.upsert_document_acl(doc_id, p_type, str(p_id).strip(), perm)
            st.success("ACL updated.")
            st.rerun()
        except ApiError as exc:
            st.error(f"ACL update failed ({exc.status_code}): {exc.detail}")
