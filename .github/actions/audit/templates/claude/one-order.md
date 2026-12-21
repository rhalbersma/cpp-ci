## One order for a type's parts

A class's data members, its constructor's parameters and its accessors come in one order. A reader who has met one
meets the others in the same sequence, and the constructor's initializer list then follows its parameter list line
for line, in the declaration order `-Wreorder` already holds it to:

```cpp
class node
{
        State m_state;
        std::optional<Action> m_action;
        node const* m_parent = nullptr;
        // ...

public:
        constexpr node(State s, Action a, node const& parent);
        [[nodiscard]] constexpr auto state() const noexcept -> State const&;
        [[nodiscard]] constexpr auto action() const noexcept -> std::optional<Action> const&;
        [[nodiscard]] constexpr auto parent() const noexcept -> node const*;
};
```

A member that no parameter sets, as a ply counted from the parent, keeps its place among the members, and a parameter
with no member of its own, as a step cost added into a running total, comes after those that have one.
