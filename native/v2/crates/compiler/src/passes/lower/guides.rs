use super::*;

impl Lower<'_, '_> {
    // All five condition sites share this frame, not the enclosing operation's
    // parameters, locals or implicit query row. Use the normal source map and
    // compiler meter, including for calls expanded inside a condition.
    fn when(&mut self, path: &str, source: &Option<ExprAst>) -> Check<Option<ExprPlanId>> {
        self.optional(self.focus, &format!("{path}.when"), source, Ty::Bool)
    }

    pub(super) fn pack_guide(&mut self, compiled: &mut CompiledGuide) -> Check<()> {
        let Some(g) = &self.doc.guide else {
            return Ok(());
        };
        if *g == PackGuide::default() {
            return Ok(());
        }
        let mut pack = PackGuide {
            title: g.title.clone(),
            role: g.role.clone(),
            focus: g.focus.clone(),
            rules: g.rules.clone(),
            entry: g.entry.clone(),
            components: g.components.clone(),
            ..Default::default()
        };
        for (name, lens) in &g.lenses {
            pack.lenses.insert(
                name.clone(),
                LensSpec {
                    label: lens.label.clone(),
                    summary: lens.summary.clone(),
                    when: self.when(&format!("guide.lenses.{name}"), &lens.when)?,
                    views: lens.views.clone(),
                },
            );
        }
        for (i, note) in g.notes.iter().enumerate() {
            pack.notes.push(NoteSpec {
                when: self.when(&format!("guide.notes.{i}"), &note.when)?,
                text: note.text.clone(),
            });
        }
        compiled.packs.insert(self.doc.pack.id.clone(), pack);
        Ok(())
    }

    pub(super) fn action_guide(
        &mut self,
        path: &str,
        guide: Option<&ActionGuide>,
    ) -> Check<Option<ActionGuide<ExprPlanId>>> {
        let Some(g) = guide else { return Ok(None) };
        Ok(Some(ActionGuide {
            alias: g.alias.clone(),
            label: g.label.clone(),
            summary: g.summary.clone(),
            when: self.when(&format!("{path}.guide"), &g.when)?,
            when_blocked: g.when_blocked.clone(),
            after: g.after.clone(),
            confirm: g.confirm,
            lens: g.lens.clone(),
            bind: g.bind.clone(),
            params: g.params.clone(),
        }))
    }

    pub(super) fn view_guide(
        &mut self,
        path: &str,
        guide: Option<&ViewGuide>,
    ) -> Check<Option<ViewGuide<ExprPlanId>>> {
        let Some(g) = guide else { return Ok(None) };
        Ok(Some(ViewGuide {
            alias: g.alias.clone(),
            label: g.label.clone(),
            summary: g.summary.clone(),
            when: self.when(&format!("{path}.guide"), &g.when)?,
            hide_empty: g.hide_empty,
            bind: g.bind.clone(),
            params: g.params.clone(),
            fields: g.fields.clone(),
        }))
    }
}
