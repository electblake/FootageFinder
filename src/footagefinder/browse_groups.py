"""Global ordering and group membership using catalog projections."""
from dataclasses import replace

import numpy as np

from .depth import DepthTree, MODEL, PROFILE_VERSION
from .file_scope import BrowseQuery, FileScope
from .search import DISPLAY_CLUSTERS, Library, PoseTree, Query, VisualNeighborCache, saved_poses


class VisualMember(dict):
    def __init__(self, db, path, media):
        super().__init__(path=path, media=media)
        self.db = db

    def __missing__(self, key):
        if key == "thumb":
            thumb, = self.db.execute("SELECT thumb FROM media WHERE id=?", (self["media"],)).fetchone()
            return thumb
        raise KeyError(key)


class BrowseGroups:
    visual_groups = Library.visual_groups

    def __init__(self, db, roots, group_cache):
        self.db = db
        self.roots = roots
        self.group_cache = group_cache
        self.visual_neighbors = VisualNeighborCache()
        self.groups = None
        self.visual_params = None
        self.depth_tree = self.pose_tree = None
        self.depth_distance = self.depth_groups = self.pose_groups = None

    def prepare(self, query, plan):
        if query.order == "Visual clusters":
            self.visual(BrowseQuery.from_filters(self.roots,Query()), query)
        if self.groups is not None and (query.included_groups or query.excluded_groups):
            excluded = self.groups.resolve(query.excluded_groups)
            included = self.groups.resolve(query.included_groups) - excluded
            if included:
                plan = plan.filter_media(int(m) for m, key in self.groups.by_media.items() if key in included)
            if excluded:
                plan = plan.filter_media((int(m) for m, key in self.groups.by_media.items() if key in excluded),
                                         exclude=True)
        if query.show_depth or query.included_depth or query.excluded_depth:
            plan = self.depth(query, plan)
        if query.show_poses or query.included_poses or query.excluded_poses:
            plan = self.poses(query, plan)
        return plan

    def depth(self, query, plan):
        if self.depth_tree is None:
            scope = FileScope.folders(self.roots)
            weights = self.db.execute(scope.select("files.media,count(*)") +
                                      " AND files.media IN (SELECT media FROM depth_profiles WHERE model=? AND version=?)"
                                      " GROUP BY files.media ORDER BY min(files.path COLLATE NOCASE),min(files.path)",
                                      (*scope.parameters,MODEL,PROFILE_VERSION))
            self.depth_weights = dict(weights)
            self.depth_items = []
            for media in self.depth_weights:
                profile, = self.db.execute("SELECT profile FROM depth_profiles WHERE media=?",(media,)).fetchone()
                self.depth_items.append(dict(media=media,thumb=media,depth_profile=np.frombuffer(profile,"f")))
            self.depth_tree = DepthTree(self.depth_items)
        if self.depth_distance != query.depth_distance:
            membership, entries = self.depth_tree.cut(query.depth_distance,self.depth_items)
            for entry in entries.values():
                thumb, = self.db.execute("SELECT thumb FROM media WHERE id=?", (entry["thumb"],)).fetchone()
                entry.update(thumb=thumb,count=0)
            for media,key in membership.items():
                entries[key]["count"] += self.depth_weights[int(media)]
            self.depth_groups = membership,entries
            self.depth_distance = query.depth_distance
        mapping, _ = self.depth_groups
        excluded = {mapping[k] for k in query.excluded_depth if k in mapping}
        included = {mapping[k] for k in query.included_depth if k in mapping} - excluded
        if included:
            plan = plan.filter_media(int(m) for m,k in mapping.items() if k in included)
        if excluded:
            plan = plan.filter_media((int(m) for m,k in mapping.items() if k in excluded),exclude=True)
        return plan

    def poses(self, query, plan):
        if self.pose_tree is None:
            scope = FileScope.folders(self.roots)
            index = {}
            for media, model, seconds, people in self.db.execute("""
                    SELECT p.media,p.model,p.seconds,p.people FROM pose_frames p JOIN media m ON m.id=p.media
                    WHERE p.media IN (""" + scope.select("files.media") + """)
                    AND ((m.kind='Image' AND p.seconds=0) OR EXISTS (
                        SELECT 1 FROM video_samples v WHERE v.media=p.media AND v.seconds=p.seconds))
                    ORDER BY p.media,p.seconds,p.model""",scope.parameters):
                index.update(saved_poses(media,model,seconds,people))
            self.pose_tree = PoseTree(index)
        files = dict(self.db.execute(plan.select("files.media,count(*)") +
                     " AND files.media IN (SELECT media FROM pose_frames) GROUP BY files.media",plan.parameters))
        self.pose_groups = self.pose_tree.cut(query.pose_distance,files)
        excluded = self.pose_groups.resolve(query.excluded_poses)
        included = self.pose_groups.resolve(query.included_poses) - excluded
        if included:
            plan = plan.filter_media(self.pose_groups.media(included))
        if excluded:
            plan = plan.filter_media(self.pose_groups.media(excluded),exclude=True)
        return plan

    def visual(self, plan, query):
        params = plan, query.weights, query.eps, query.minimum
        if params == self.visual_params and not query.build_visual:
            return
        members = []
        self.by_path, self.features = {}, {}
        features = self.db.execute("SELECT media.id,media.features FROM (" + plan.select("DISTINCT files.media") +
                                   ") AS matches JOIN media ON media.id=matches.media", plan.parameters)
        self.features = {media: np.frombuffer(blob,"f") for media,blob in features}
        for path, media in self.db.execute(plan.select("files.path,files.media") +
                                           " ORDER BY browse_name(path),path COLLATE NOCASE,path", plan.parameters):
            if query.work is not None and query.work.stopped():
                return
            item = VisualMember(self.db,path,media)
            members.append(item)
            self.by_path[path] = item

        weights = np.repeat(np.float32(query.weights), [96,48,48,21,5,1])
        self.groups = self.visual_groups(members,query,weights)
        self.visual_params = None if self.groups.partial or query.work and query.work.stopped() else params
        self.features.clear()
        self.by_path.clear()

    def similarity(self, query, plan, faces):
        if query.face is not None:
            scores = {}
            anchor = np.frombuffer(faces.faces[query.face]["embedding"],"f")
            for face in faces.faces.values():
                media = face["media"]
                value = float(anchor @ np.frombuffer(face["embedding"],"f"))
                scores[media] = max(scores.get(media,-1.0),value)
            self.face_scores = scores
            matches = {media for media,score in scores.items() if score >= query.threshold}
            plan = plan.filter_media(matches,exclude=query.reverse_match)
            if not query.reverse_match and query.order == "Name" and query.reference is None:
                self.db.create_function("face_score",1,lambda media: scores[media],deterministic=True)
                plan = replace(plan,rank="-face_score(files.media)",sort_name=True,
                               order="-face_score(files.media),browse_name(path),path COLLATE NOCASE,path")
        if query.reference is not None:
            weights = np.repeat(np.float32(query.weights),[96,48,48,21,5,1])
            blob, = self.db.execute("SELECT features FROM media WHERE id=?", (query.reference,)).fetchone()
            vector = np.frombuffer(blob,"f") * weights
            vector /= np.linalg.norm(vector)
            def distance(features):
                values = np.frombuffer(features,"f") * weights
                return float(np.linalg.norm(values / np.linalg.norm(values) - vector))
            self.distance = distance
            self.db.create_function("browse_distance",1,distance,deterministic=True)
            plan = replace(plan,rank="browse_distance(features)",sort_name=True,
                           order="browse_distance(features),browse_name(path),path COLLATE NOCASE,path")
        return plan

    def decorate(self, query, rows, features):
        if query.reference is not None:
            for item in rows:
                item["caption"] = f"Distance {self.distance(features[item['media']]):.3f}"
        elif query.order in ("Visual clusters",DISPLAY_CLUSTERS):
            index = self.groups.named(query.group_names)
            colors = {key:i for i,key in enumerate(self.groups.entries)}
            for item in rows:
                if item["path"] in self.groups.rank:
                    key = self.groups.by_media[str(item["media"])]
                    item["caption"] = index[key]["title"]
                    if key != "ungrouped":
                        item.update(cluster_key=key,cluster_color=colors[key])
        elif query.face is not None and not query.reverse_match:
            for item in rows:
                item["caption"] = f"Cosine {self.face_scores[item['media']]:.3f}"

    def sort(self, query, plan):
        if query.order == DISPLAY_CLUSTERS:
            self.visual(plan,query)
        if query.reference is None and query.order in (DISPLAY_CLUSTERS, "Visual clusters") and not query.work.stopped():
            self.db.execute("CREATE TEMP TABLE IF NOT EXISTS cluster_order(path TEXT PRIMARY KEY,rank INTEGER)")
            self.db.execute("DELETE FROM cluster_order")
            self.db.executemany("INSERT INTO cluster_order VALUES(?,?)", self.groups.rank.items())
            rank = "coalesce((SELECT rank FROM cluster_order WHERE path=files.path),9223372036854775807)"
            plan = replace(plan, rank=rank, order=rank+",path COLLATE NOCASE,path")
        return plan
